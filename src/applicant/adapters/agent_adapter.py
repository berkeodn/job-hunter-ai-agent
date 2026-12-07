"""AI agent adapter using browser-use + Gemma 4 for autonomous form filling."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Any

from ..base import SCREENSHOT_DIR, ApplicantProfile, ApplyResult, BaseAdapter, JobContext
from ..browser.email_verifier import fetch_linkedin_verification_code
from ..browser.stealth import SESSION_PATH, _LAUNCH_ARGS, _USER_AGENT
from .loop_watchdog import ActionLoopWatchdog, idle_stop_reason, missing_index_stop_reason
from .sign_in_guard import sign_in_stop_reason

MAX_AGENT_STEPS = 100

# browser-use ActionLoopDetector: stop the run when either metric reaches this (see get_nudge_message thresholds).
BROWSER_LOOP_STOP_REPETITION = 10
BROWSER_LOOP_STOP_STAGNATION = 10

logger = logging.getLogger(__name__)


def _label_suggests_email(label: str, name: str) -> bool:
    combined = f"{label} {name}".lower()
    return any(
        p in combined for p in ("email", "e-mail", "e-posta", "mail address", "correo")
    )


def _is_masked_email_placeholder(value: str) -> bool:
    """True if the model passed a redacted placeholder instead of a real address."""
    t = (value or "").strip()
    if not t:
        return True
    tl = t.lower()
    if tl in ("***", "***@***", "[redacted]", "redacted", "<email>", "n/a"):
        return True
    if "@" not in t and set(t) <= {"*", "."}:
        return True
    return False


# Shared with force_click_element — LinkedIn typeahead options often live in Shadow DOM.
FORCE_CLICK_FIND_JS = """(args) => {
                    let el;
                    const t = (args.text || '').trim();
                    const sel = (args.selector || '').trim();
                    const askedQ = (args.question || '').trim();

                    // Radio, checkbox, option and Yes/No button rows by their visible text, scoped to a
                    // question when given: "No" is usually on the page once per Yes/No question.
                    const fold = (s) => (s || '').replace(/\\s+/g, ' ').replace(/\\s*\\*+\\s*$/, '').trim().toLowerCase();
                    // A consent line passed as its own question (run 47351806707) is the label to click:
                    // as a question, the next group after it was the cookie banner's.
                    const sameLine = (a, b) => fold(a) === fold(b) || (Math.min(fold(a).length, fold(b).length) >= 20
                        && (fold(a).includes(fold(b)) || fold(b).includes(fold(a))));
                    const q = askedQ && !sameLine(askedQ, t) ? askedQ : '';
                    const shown = (n) => {
                        if (!n) return false;
                        const r = n.getBoundingClientRect();
                        return r.width > 0 && r.height > 0;
                    };
                    const OPTION_SEL = 'input[type="radio"], input[type="checkbox"], [role="radio"], '
                        + '[role="checkbox"], [role="option"], [aria-pressed]';
                    const CHOICE_SEL = OPTION_SEL + ', button, [role="button"]';
                    const ANSWER_WORDS = ['yes', 'no', 'evet', 'hayır', 'hayir', 'true', 'false'];
                    const optionText = (o) => {
                        if (o.labels && o.labels.length) return o.labels[0].textContent;
                        const wrap = o.closest('label');
                        if (wrap) return wrap.textContent;
                        return o.getAttribute('aria-label') || o.textContent || o.getAttribute('value') || '';
                    };
                    const optionShown = (o) => shown(o) || (o.labels && o.labels.length > 0 && shown(o.labels[0]));
                    // A hidden duplicate (aria-hidden input behind a styled button) is not an option of its own.
                    const real = (o) => o.getAttribute('aria-hidden') !== 'true' && optionShown(o);
                    const groupOf = (o) => (o.tagName === 'INPUT' && o.name ? 'name:' + o.name
                        : (o.closest('[role="radiogroup"], [role="group"], fieldset, [role="listbox"]')
                           || o.parentElement));
                    const isText = (o, wf) => fold(optionText(o)) === wf;
                    const hasText = (o, wf) => isText(o, wf) || (wf.length >= 4 && fold(optionText(o)).includes(wf));
                    // One option drawn twice (a role=radio row around a native input) counts once: the innermost.
                    const innermost = (nodes) => nodes.filter((n) => !nodes.some((m) => m !== n && n.contains(m)));
                    const optionsNamed = (wf, withButtons) => innermost([...document.querySelectorAll(
                        withButtons ? CHOICE_SEL : OPTION_SEL)].filter((o) => real(o) && isText(o, wf)));
                    const questionNode = (qf) => {
                        let best = null;
                        for (const n of document.querySelectorAll('body *')) {
                            if (n.matches('script, style, option') || !shown(n)) continue;
                            if (fold(n.textContent).includes(qf) && (!best || best.contains(n))) best = n;
                        }
                        return best;
                    };
                    const follows = (a, b) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
                    const pickUnder = (question, wanted) => {
                        const qf = fold(question);
                        const wf = fold(wanted);
                        // A list opened for this question (often drawn outside the form) holds its answers.
                        const listed = innermost([...document.querySelectorAll('[role="listbox"] [role="option"]')]
                            .filter((o) => real(o) && hasText(o, wf)));
                        if (listed.length) return {el: listed[0]};
                        const qNode = questionNode(qf);
                        if (!qNode) return {missing: true};
                        // The question's options follow its text: the first group of choices after it.
                        for (let b = qNode; b && b !== document.documentElement; b = b.parentElement) {
                            const after = innermost([...b.querySelectorAll(CHOICE_SEL)].filter((o) => real(o)
                                && (follows(qNode, o) || qNode.contains(o))
                                && (o.matches(OPTION_SEL) || hasText(o, wf))));
                            if (!after.length) continue;
                            const group = groupOf(after[0]);
                            const own = after.filter((o) => groupOf(o) === group);
                            const hit = own.find((o) => isText(o, wf)) || own.find((o) => hasText(o, wf));
                            if (hit) return {el: hit};
                            const names = [...new Set(own.map((o) => fold(optionText(o)).slice(0, 40)))];
                            return {error: 'No option "' + wanted + '" under "' + question + '". Its options: '
                                + names.join(' | ')};
                        }
                        return {missing: true};
                    };

                    let missingQuestion = false;
                    if (t && q) {
                        const picked = pickUnder(q, t);
                        if (picked.error) return JSON.stringify({error: picked.error});
                        if (picked.el) el = picked.el;
                        missingQuestion = !!picked.missing;
                    }
                    if (t && !el) {
                        const wf = fold(t);
                        const same = optionsNamed(wf, ANSWER_WORDS.includes(wf));
                        const groups = new Set(same.map(groupOf));
                        if (groups.size > 1) {
                            return JSON.stringify({error: (missingQuestion
                                ? 'No question "' + q + '" on the page. Copy its text exactly as shown. '
                                : '') + '"' + t + '" is an option under ' + groups.size + ' questions on this page. '
                                + 'Call force_click_element again with question=<that question text as shown>.'});
                        }
                    }

                    const deepQuerySelectorAll = (selectorsCsv) => {
                        const sels = selectorsCsv.split(",").map((s) => s.trim()).filter(Boolean);
                        const seen = new Set();
                        const out = [];
                        const addFrom = (root) => {
                            if (!root || !root.querySelectorAll) return;
                            for (const oneSel of sels) {
                                try {
                                    root.querySelectorAll(oneSel).forEach((n) => {
                                        if (!seen.has(n)) {
                                            seen.add(n);
                                            out.push(n);
                                        }
                                    });
                                } catch (e) { /* invalid sel */ }
                            }
                            const desc = root.querySelectorAll("*");
                            for (let i = 0; i < desc.length; i++) {
                                const n = desc[i];
                                if (n.shadowRoot) addFrom(n.shadowRoot);
                            }
                        };
                        addFrom(document);
                        return out;
                    };

                    if (t && !el) {
                        // Consent checkboxes: <input> has no text; label often contains <a href> (opens new tab
                        // if the click is not on the real input). Match the right row, then we DOM-click
                        // the input later (not the label) when text sounds like consent.
                        (function() {
                            const tNorm = t.replace(/\\s*\\*+\\s*$/g, "").trim().toLowerCase();
                            if (!/agree|onay|clarif|term|şart|koşul|kabul|accept|consent/.test(tNorm)) return;
                            const cbs = [...document.querySelectorAll('input[type="checkbox"]')];
                            if (cbs.length < 1) return;
                            const getRowText = (inp) => {
                                if (inp.labels && inp.labels.length) {
                                    return (inp.labels[0].textContent || "").toLowerCase();
                                }
                                const iid = (inp.getAttribute("id") || "");
                                if (iid) {
                                    try {
                                        const L = document.querySelector("label[for=" + JSON.stringify(iid) + "]");
                                        if (L) return (L.textContent || "").toLowerCase();
                                    } catch (e) { /* ignore */ }
                                }
                                const L2 = inp.closest("label");
                                if (L2) return (L2.textContent || "").toLowerCase();
                                const row = inp.closest("div, li, tr, p, [role=row], fieldset, label");
                                return (row && row.textContent ? row.textContent : "").toLowerCase().slice(0, 800);
                            };
                            const wantClar = tNorm.indexOf("clarif") >= 0;
                            const wantTerms = tNorm.indexOf("clarif") < 0
                                && (tNorm.indexOf("term") >= 0 || tNorm.indexOf("şart") >= 0
                                    || tNorm.indexOf("condition") >= 0);
                            const isRowClar = (row) => (row || "").indexOf("clarif") >= 0;
                            const isRowTerms = (row) => {
                                const s = (row || "").toLowerCase();
                                if (s.indexOf("clarif") >= 0) return false;
                                return s.indexOf("term") >= 0 || s.indexOf("şart") >= 0
                                    || s.indexOf("koşul") >= 0 || s.indexOf("condition") >= 0;
                            };
                            if (cbs.length === 1) {
                                const cb0 = cbs[0];
                                const row0 = getRowText(cb0);
                                if (wantClar && isRowClar(row0)) { el = cb0; return; }
                                if (wantTerms && isRowTerms(row0)) { el = cb0; return; }
                            }
                            for (const cb of cbs) {
                                const row = getRowText(cb);
                                const isClar = isRowClar(row);
                                const isTerms = isRowTerms(row);
                                if (wantClar && isClar) { el = cb; return; }
                                if (wantTerms && isTerms) { el = cb; return; }
                            }
                        })();

                        const labels = [...document.querySelectorAll('label')];
                        const exactLabel = labels.find(l =>
                            l.textContent.trim() === t && l.offsetParent !== null
                        );
                        const partialLabel = !exactLabel && !el && labels.find(l =>
                            l.textContent.trim().includes(t) && l.offsetParent !== null
                        );
                        const matchLabel = exactLabel || partialLabel;
                        if (matchLabel && !el) {
                            const forId = matchLabel.getAttribute('for');
                            if (forId) {
                                const inp = document.getElementById(forId);
                                if (inp && (inp.type === 'radio' || inp.type === 'checkbox')) {
                                    // Label with legal <a> links: never use the label as the click target.
                                    if (matchLabel.querySelector("a[href]")) { el = inp; }
                                    else {
                                        const r = inp.getBoundingClientRect();
                                        const style = getComputedStyle(inp);
                                        const hidden = r.width < 5 || r.height < 5
                                            || style.opacity === "0" || style.visibility === "hidden";
                                        el = hidden ? matchLabel : inp;
                                    }
                                } else {
                                    el = matchLabel;
                                }
                            }
                            if (!el) el = matchLabel;
                        }

                        if (!el) {
                            let scopeNodes;
                            if (sel) {
                                try {
                                    scopeNodes = [...document.querySelectorAll(sel)];
                                } catch (e) {
                                    scopeNodes = [...document.querySelectorAll('*')];
                                }
                            } else {
                                scopeNodes = [...document.querySelectorAll('*')];
                            }
                            const scope = scopeNodes;
                            el = scope.find(e =>
                                e.textContent.trim() === t
                                && e.offsetParent !== null
                                && e.children.length === 0
                            );
                            if (!el) el = scope.find(e =>
                                e.textContent.trim() === t
                                && e.offsetParent !== null
                            );
                            if (!el) el = scope.find(e =>
                                e.innerText && e.innerText.includes(t)
                                && e.offsetParent !== null
                                && e.children.length === 0
                            );

                            if (!el) {
                                const shorter = t.substring(0, 30);
                                el = scope.find(e =>
                                    e.textContent.includes(shorter)
                                    && e.offsetParent !== null
                                    && e.children.length === 0
                                );
                            }
                        }

                        if (!el && t) {
                            const trFold = (s) => {
                                let x = (s || "").replace(/\\s+/g, " ").trim().toLowerCase();
                                const map = {
                                    "ı": "i", "İ": "i", "i̇": "i",
                                    "ş": "s", "ğ": "g", "ü": "u", "ö": "o", "ç": "c",
                                    "â": "a", "î": "i", "û": "u",
                                };
                                for (const [k, v] of Object.entries(map)) {
                                    x = x.split(k).join(v);
                                }
                                try {
                                    x = x.normalize("NFD").replace(/[\u0300-\u036f]/g, "");
                                } catch (e) { /* ignore */ }
                                return x;
                            };
                            const foldLoc = (s) => {
                                let x = trFold(s);
                                x = x.replace(/\\bturkey\\b/g, "turkiye");
                                return x;
                            };
                            const optVisible = (o) => {
                                const r = o.getBoundingClientRect();
                                const st = getComputedStyle(o);
                                return r.width >= 1 && r.height >= 1
                                    && st.visibility !== "hidden"
                                    && st.display !== "none"
                                    && parseFloat(st.opacity || "1") > 0.05;
                            };
                            const txt = (o) => (o.innerText || o.textContent || "");
                            const optSel = [
                                '[role="option"]',
                                '[role="menuitemcheckbox"]',
                                '[role="menuitem"]',
                                '[id^="basic-result-"]',
                                'li[role="presentation"]',
                                '[class*="search-typeahead-v2"] [role="option"]',
                                '[class*="typeahead"] [role="option"]',
                                '[class*="jobs-easy-apply"] [role="option"]',
                                '[class*="artdeco-typeahead"] [role="option"]',
                                'div[class*="typeahead-result"]',
                            ].join(", ");
                            const opts = deepQuerySelectorAll(optSel).filter(optVisible);
                            const nt = foldLoc(t);
                            const parts = nt.split(",").map((p) => p.trim()).filter(Boolean);
                            const scoreOpt = (o) => {
                                const s = foldLoc(txt(o));
                                if (s === nt) return 100;
                                if (s.includes(nt) && nt.length >= 4) return 80;
                                if (parts.length >= 2
                                    && parts.every((p) => p.length >= 2 && s.includes(p))) return 70;
                                if (parts.length && parts[0].length >= 3 && s.includes(parts[0])) return 50;
                                return 0;
                            };
                            let best = null;
                            let bestScore = 0;
                            for (const o of opts) {
                                const sc = scoreOpt(o);
                                if (sc > bestScore) { bestScore = sc; best = o; }
                            }
                            if (bestScore >= 50) el = best;
                        }

                        if (!el) {
                            const allEls = [...document.querySelectorAll('*')];
                            const textEl = allEls.find(e =>
                                e.children.length === 0
                                && e.innerText && e.innerText.includes(t)
                                && e.offsetParent !== null
                            ) || allEls.find(e =>
                                e.innerText && e.innerText.includes(t)
                                && e.offsetParent !== null
                            );
                            if (textEl) {
                                const cb = textEl.closest('label, [role="checkbox"], [role="radio"]');
                                if (cb) el = cb;
                                else {
                                    const parent = textEl.parentElement;
                                    if (parent) {
                                        const nearCb = parent.querySelector(
                                            'input[type="checkbox"], input[type="radio"], [role="checkbox"]'
                                        );
                                        if (nearCb) el = nearCb;
                                        else el = textEl;
                                    } else el = textEl;
                                }
                            }
                        }
                    }
                    if (!el && sel && !t) {
                        let matches;
                        try {
                            matches = document.querySelectorAll(sel);
                        } catch (e) {
                            matches = [];
                        }
                        if (matches.length === 1) el = matches[0];
                    }
                    if (!el) return JSON.stringify({error: 'Element not found for text="' + t + '"'});

                    let target = el;

                    // Consent / legal lines often wrap a native checkbox with visible text that includes
                    // <a href> links — clicking center of the label opens a new tab. Prefer the
                    // input, or the LEFT side of the label (not the link).
                    const isHiddenToggle = (inp) => {
                        if (!inp || (inp.type !== 'checkbox' && inp.type !== 'radio')) return true;
                        const r = inp.getBoundingClientRect();
                        const st = getComputedStyle(inp);
                        return r.width < 5 || r.height < 5
                            || st.opacity === '0' || st.visibility === 'hidden';
                    };
                    if (el.tagName === 'A' && el.getAttribute('href')) {
                        const lab = el.closest('label');
                        if (lab) {
                            const inp = lab.querySelector('input[type="checkbox"], input[type="radio"]');
                            if (inp && !isHiddenToggle(inp)) {
                                target = inp;
                                el = inp;
                            } else if (inp) {
                                target = lab;
                                el = lab;
                            }
                        }
                    } else if (el.tagName === 'LABEL') {
                        const inp = el.querySelector('input[type="checkbox"], input[type="radio"]');
                        if (inp && !isHiddenToggle(inp)) {
                            target = inp;
                            el = inp;
                        } else if (inp) {
                            target = el;
                        }
                    }

                    if (el.tagName === 'INPUT'
                        && (el.type === 'radio' || el.type === 'checkbox')) {
                        const r = el.getBoundingClientRect();
                        const style = getComputedStyle(el);
                        const hidden = r.width < 5 || r.height < 5
                            || style.opacity === '0' || style.visibility === 'hidden';
                        if (hidden && el.id) {
                            const lbl = document.querySelector("label[for=" + JSON.stringify(el.id) + "]");
                            if (lbl) {
                                // Click left part of label so we do not hit an <a> in the same row.
                                target = lbl;
                            } else {
                                const lab = el.closest('label');
                                if (lab) target = lab;
                            }
                        }
                    }

                    // Native consent: click the real <input> in the page (not label/CDP) so a legal
                    // <a> in the same row is not the hit target; return early so we skip CDP.
                    {
                        const tNorm0 = (t || "").replace(/\\s*\\*+\\s*$/g, "").trim().toLowerCase();
                        if (!/agree|onay|clarif|term|şart|koşul|kabul|accept|consent/.test(tNorm0)) { /* not consent */ }
                        else {
                        let inp0 = null;
                        if (target && target.tagName === "INPUT"
                            && (target.type === "checkbox" || target.type === "radio")) { inp0 = target; }
                        else if (el && el.tagName === "INPUT"
                            && (el.type === "checkbox" || el.type === "radio")) { inp0 = el; }
                        else if (target && target.querySelector) {
                            inp0 = target.querySelector("input[type=checkbox], input[type=radio]");
                        }
                        if (inp0 && !inp0.disabled) {
                            inp0.scrollIntoView({ block: "center" });
                            if (inp0.type === "checkbox" && !inp0.checked) { inp0.click(); }
                            else if (inp0.type === "radio") { inp0.click(); }
                            return JSON.stringify({
                                x: 0, y: 0,
                                tag: "INPUT",
                                role: inp0.getAttribute("role") || "consent",
                                text: t.slice(0, 50),
                                ariaChecked: String(inp0.checked),
                                skipCdp: true,
                                programmatic: true
                            });
                        }
                        }
                    }

                    let radio = target.closest('[role="radio"], [role="checkbox"], [role="option"]');
                    if (!radio) {
                        for (let p = target.parentElement; p && p !== document.body; p = p.parentElement) {
                            const r = p.getAttribute('role');
                            if (r === 'radio' || r === 'checkbox' || r === 'option') {
                                radio = p; break;
                            }
                        }
                    }
                    if (radio) target = radio;

                    // A ticked checkbox stays ticked: run 47365196155 clicked the consent line again before
                    // Submit and the second click unticked it.
                    const box = target.tagName === 'INPUT' ? target
                        : (target.control || (target.querySelector && target.querySelector('input[type="checkbox"]')));
                    if ((box && box.type === 'checkbox' && box.checked)
                        || (target.getAttribute('role') === 'checkbox' && target.getAttribute('aria-checked') === 'true')) {
                        return JSON.stringify({alreadyChecked: true, tag: target.tagName, text: t.slice(0, 50)});
                    }

                    target.scrollIntoView({block: 'center'});
                    const rect = target.getBoundingClientRect();
                    let cx = Math.round(rect.x + rect.width / 2);
                    let cy = Math.round(rect.y + rect.height / 2);
                    // Label or custom row with a legal <a> link: center often hits the link (new tab).
                    const nudgeIfLegalLink = (node) => {
                        if (!node) return;
                        const hasLink = node.querySelector && node.querySelector('a[href]');
                        if (!hasLink) return;
                        const sub = node.querySelector('input[type="checkbox"], input[type="radio"]');
                        const sr = sub ? sub.getBoundingClientRect() : { width: 0, height: 0 };
                        if (sub && sr.width >= 4 && sr.height >= 4) {
                            return;
                        }
                        const leftNudge = Math.max(10, Math.min(36, rect.width * 0.14));
                        cx = Math.round(rect.x + leftNudge);
                    };
                    if (target.tagName === 'LABEL') {
                        nudgeIfLegalLink(target);
                    } else if (target.getAttribute('role') === 'checkbox' || target.getAttribute('role') === 'radio') {
                        nudgeIfLegalLink(target);
                    }

                    return JSON.stringify({
                        x: cx,
                        y: cy,
                        tag: target.tagName,
                        role: target.getAttribute('role') || 'none',
                        text: t.slice(0, 50),
                        ariaChecked: target.getAttribute('aria-checked')
                    });
                }"""

# LinkedIn Easy Apply: single-typeahead-entity fields (location, school, company, …) share the same combobox pattern.
LINKEDIN_TYPEAHEAD_INPUT_FIND_JS = """(args) => {
    const idPart = (args.idContains || '').trim();
    const labelNeedle = (args.labelSubstring || '').trim().toLowerCase();
    let el = null;

    const labelMatches = (inp) => {
        if (!labelNeedle || !inp) return false;
        if (inp.labels && inp.labels.length) {
            for (let i = 0; i < inp.labels.length; i++) {
                const t = (inp.labels[i].textContent || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                if (t.includes(labelNeedle)) return true;
            }
        }
        return false;
    };

    if (idPart) {
        const candidates = [];
        document.querySelectorAll('input[id]').forEach((inp) => {
            const id = inp.id || '';
            if (id.indexOf(idPart) >= 0 && (inp.getAttribute('role') || '') === 'combobox') {
                candidates.push(inp);
            }
        });
        if (candidates.length === 0) {
            document.querySelectorAll('input[id]').forEach((inp) => {
                const id = inp.id || '';
                if (id.indexOf(idPart) >= 0) candidates.push(inp);
            });
        }
        if (candidates.length === 1) {
            el = candidates[0];
        } else if (candidates.length > 1 && labelNeedle) {
            el = candidates.find(labelMatches) || candidates[0];
        } else if (candidates.length > 0) {
            el = candidates[0];
        }
    }
    if (!el && labelNeedle) {
        const labels = [...document.querySelectorAll('label')];
        const lbl = labels.find(l => {
            const t = (l.textContent || '').replace(/\\s+/g, ' ').trim().toLowerCase();
            return t.includes(labelNeedle);
        });
        if (lbl) {
            const fid = lbl.getAttribute('for');
            if (fid) el = document.getElementById(fid);
        }
    }
    if (!el && labelNeedle) {
        const inputs = document.querySelectorAll('input[role="combobox"]');
        for (let i = 0; i < inputs.length; i++) {
            const al = (inputs[i].getAttribute('aria-label') || '').toLowerCase();
            const ph = (inputs[i].getAttribute('placeholder') || '').toLowerCase();
            if (al.includes(labelNeedle) || ph.includes(labelNeedle)) {
                el = inputs[i];
                break;
            }
        }
    }
    if (!el || el.tagName !== 'INPUT') {
        return JSON.stringify({found: false});
    }
    el.scrollIntoView({block: 'center'});
    el.focus();
    try { el.click(); } catch (e) {}
    return JSON.stringify({found: true, id: el.id || ''});
}"""


# Appended when the agent has only scrolled or waited for settings.agent_idle_steps_nudge steps in a row.
AGENT_IDLE_PROMPT = (
    "You have only scrolled or waited for several steps in a row without filling anything. Stop scrolling. "
    "Fill the field you can see now; to pick from a list, type into it to filter (never scroll the list). "
    "If a field cannot be filled after 2 tries, skip it and go on to the next one."
)

# Appended when settings.agent_missing_index_nudge recent steps used an index that is not on the page.
AGENT_MISSING_INDEX_PROMPT = (
    "Your recent actions used an element index that is not on the page. Take indices only from the current "
    "element list. Radio buttons, Yes/No answers and checkboxes are often not in the list: click them with "
    "force_click_element(text=<the option as shown>, question=<its question as shown>). If that fails twice, "
    "skip the question."
)


def _pick_failed(result_text: str) -> bool:
    """force-click found no row to click: not found, or the same text under several questions."""
    text = result_text.lower()
    return "not found for text" in text or "element not found" in text or "is an option under" in text


def _add_context(agent: Any, text: str) -> bool:
    """Put `text` into the agent's next model call; False when this browser-use has no hook for it."""
    from browser_use.llm.messages import UserMessage

    manager = getattr(agent, "_message_manager", None)
    if manager is None or not hasattr(manager, "_add_context_message"):
        return False
    manager._add_context_message(UserMessage(content=text))
    return True


# Appended once per run when ActionLoopDetector.get_nudge_message() is set (browser-use loop nudge).
AGENT_LOOP_MID_RUN_PROMPT = """
LOOP RECOVERY — Same steps without progress. Change strategy; do not repeat the same failing call.
- Base every decision on the LATEST screenshot only; element indices change after each step. Never use search_page or find_elements (they mislead).
- WRONG FIELD: If text went into email instead of another field (e.g. Nationalities), STOP reusing that index. Click the correct question row/control to move focus, then use ONLY the NEW index from the latest element list for that label — never assume email's index equals another field's index.
- React / custom dropdowns and radios: force_click_element(text=<the EXACT visible option>, question=<its question>) (Evet not Yes if the UI shows Evet). Nationalities-style fields may hide typed text but still filter the list — select from the list, do not re-type the same keyword.
- If "0 results", clear the field, reopen the list, then pick from what you see.
- If force_click failed: read its message (it lists the question's options), retry once with the real on-screen string, then try click(index=...) from a fresh element list; dismiss cookie/consent bars if they cover the target.
- A field you filled with a private value shows a <secret> name instead of its text: it is filled, do not type it again.
- Same tool + same parameters: at most twice, then switch tool, target, or scroll. After ~4 attempts on one field, SKIP that field and continue.
- LinkedIn typeahead comboboxes (Location, School, …): use fill_linkedin_typeahead(...) first; if stuck — wait(2); force_click_element or click(index) on [role=option]. Do not manually send_keys ArrowDown/Enter (the tool may use CDP keys internally).
- Intl phone: type the phone placeholder with +90 into the number box first; to change the country, type 'Turkey' to filter the list. Never scroll a country list or any open dropdown: it scrolls the whole page.
- Scrolling up and down without filling anything is a loop: fill the field in front of you, or skip it and go on.
- Placeholder/example emails must be cleared and replaced with the real address.
- Submit/Next errors: read ALL messages; fix each named field — not only the last one you touched.
- If the visible page shows CAPTCHA, Cloudflare "Verify", or "Just a moment...", stop looping and report CAPTCHA_BLOCKED per your instructions.
"""


class AgentAdapter(BaseAdapter):
    name = "agent"

    async def apply(
        self, url: str, profile: ApplicantProfile, context: JobContext | None = None
    ) -> ApplyResult:
        try:
            # browser-use sends usage telemetry unless told not to; it has no business here.
            os.environ.setdefault("ANONYMIZED_TELEMETRY", "false")
            from browser_use import Agent, BrowserProfile

            from config import settings
            from src.applicant.agent_llm import ProviderKeys, build_agent_llm, parse_model_list, shared_limiter

            from .agent_letter import cover_letter_block, documents_kept_out_of_logs, letter_file_paths
            from .agent_secrets import (
                FormSecretsTools,
                agent_sensitive_data,
                linkedin_login_instructions,
                private_value_shapes,
            )

            agent_models = parse_model_list(settings.agent_models)
            llm = build_agent_llm(
                agent_models,
                ProviderKeys(gemini=settings.gemini_api_key, nvidia=settings.nvidia_api_key),
                lambda name: shared_limiter(name, settings.model_rate_limits, settings.default_rate_limit),
                cooldown_s=settings.agent_model_cooldown_s,
                answer_timeout_s=settings.agent_model_answer_timeout_s,
            )
            logger.info("Agent models (in order): %s", ", ".join(agent_models))

            is_linkedin = "linkedin.com" in url.lower()
            has_session = SESSION_PATH.exists()

            import re
            normalized_url = re.sub(
                r"https?://[a-z]{2}\.linkedin\.com",
                "https://www.linkedin.com",
                url,
            )

            login_instructions = ""
            if is_linkedin:
                login_instructions = linkedin_login_instructions(
                    url, normalized_url, has_session, settings.linkedin_email,
                    bool(settings.linkedin_password),
                )

            from src.debug_bundle import keep_step_screenshots

            from ..salary.exchange_rates import fetch_live_try_rates
            from ..salary.salary_convert import (
                compute_equivalents,
                format_equivalents_hint,
                parse_tl_net_monthly,
            )
            from .agent_task import TaskInputs, build_task, salary_block
            from .list_pick import DESCRIPTION as LIST_PICK_DESCRIPTION
            from .list_pick import SessionListOps, pick_option

            eq = None
            try:
                live = await asyncio.to_thread(fetch_live_try_rates)
                if live:
                    eq = compute_equivalents(
                        profile.salary_expectation,
                        live.try_per_usd,
                        live.try_per_eur,
                        live.source,
                        net_to_gross=settings.salary_net_to_gross_multiplier,
                    )
                else:
                    logger.warning("Live FX unavailable; using config fallback for salary hints")
                    eq = compute_equivalents(
                        profile.salary_expectation,
                        settings.try_usd_rate_fallback,
                        settings.try_eur_rate_fallback,
                        "config_fallback",
                        net_to_gross=settings.salary_net_to_gross_multiplier,
                    )
            except Exception as e:
                logger.warning("Salary equivalent computation failed: %s", e)
            tl_net = eq.tl_monthly_net if eq is not None else parse_tl_net_monthly(profile.salary_expectation)
            task_prompt = build_task(profile, TaskInputs(
                url=url,
                is_linkedin=is_linkedin,
                login_instructions=login_instructions,
                salary=salary_block(profile.salary_expectation, format_equivalents_hint(eq) if eq else "", tl_net),
                cover_letter=cover_letter_block(context),
            ))

            from browser_use import ActionResult

            tools = FormSecretsTools(repeat_limit=settings.agent_repeat_action_limit)

            async def _force_click_evaluate_and_cdp(
                browser_session,
                page,
                text: str,
                selector: str = "",
                log_name: str = "force_click_element",
                question: str = "",
            ):
                import json as _json

                raw = await page.evaluate(
                    FORCE_CLICK_FIND_JS, {"selector": selector, "text": text, "question": question}
                )
                info = _json.loads(raw) if isinstance(raw, str) else raw
                if not info or "error" in info:
                    msg = info.get("error", "Unknown error") if info else "No result"
                    logger.warning("%s: %s", log_name, msg)
                    return ActionResult(extracted_content=str(msg))

                if info.get("alreadyChecked"):
                    logger.info("%s: %r is already checked; not clicked again", log_name, info.get("text", ""))
                    return ActionResult(extracted_content=(
                        f"'{info.get('text', '')}' is already checked; left as it is (clicking again would untick it)."))

                tag = info.get("tag", "?")
                role = info.get("role", "?")
                if info.get("programmatic") and info.get("skipCdp"):
                    ac = info.get("ariaChecked", "")
                    logger.info(
                        "%s: native consent %s[role=%s] toggled in-page (skip CDP), ariaChecked=%s",
                        log_name,
                        tag,
                        role,
                        ac,
                    )
                    return ActionResult(
                        extracted_content=(
                            f"Consent input toggled in-page (not coordinate click): {tag} checked={ac}. "
                            "Do not use click(index) on the consent line — the index can be a <a> link. "
                            "If Apply stays disabled, scroll; fix Max/required; retry force_click_element."
                        )
                    )

                x, y = info["x"], info["y"]
                logger.info(
                    "%s: found %s[role=%s] at (%d,%d), sending CDP click",
                    log_name,
                    tag,
                    role,
                    x,
                    y,
                )

                try:
                    cdp_session = await browser_session.get_or_create_cdp_session()
                    client = cdp_session.cdp_client
                    sid = cdp_session.session_id

                    for event_type in ("mousePressed", "mouseReleased"):
                        await client.send_raw(
                            "Input.dispatchMouseEvent",
                            {
                                "type": event_type,
                                "x": x,
                                "y": y,
                                "button": "left",
                                "clickCount": 1,
                            },
                            session_id=sid,
                        )
                except Exception as e:
                    logger.warning("CDP click failed (%s), falling back to JS dispatch", e)
                    fallback_js = """(args) => {
                        const el = document.elementFromPoint(args.x, args.y);
                        if (!el) return 'No element at coordinates';
                        el.click();
                        el.dispatchEvent(new Event('change', {bubbles: true}));
                        return 'JS fallback clicked: ' + el.tagName;
                    }"""
                    fb_result = await page.evaluate(fallback_js, {"x": x, "y": y})
                    return ActionResult(extracted_content=str(fb_result))

                import asyncio as _aio

                await _aio.sleep(0.3)

                verify_js = """(args) => {
                    const el = document.elementFromPoint(args.x, args.y);
                    if (!el) return 'no element at point';
                    const radio = el.closest('[role="radio"], [role="checkbox"]');
                    if (radio) return 'aria-checked=' + radio.getAttribute('aria-checked');
                    return 'clicked ' + el.tagName + ' (no aria role)';
                }"""
                verify = await page.evaluate(verify_js, {"x": x, "y": y})
                result_msg = f"CDP clicked {tag}[role={role}] '{info.get('text','')}' → {verify}"
                logger.info("%s result: %s", log_name, result_msg)
                return ActionResult(extracted_content=result_msg)

            @tools.action(description=(
                "Fetch the LinkedIn email verification code. "
                "Call this when LinkedIn asks for a verification code sent to email. "
                "Returns the 6-digit code or an error message."
            ))
            async def get_linkedin_verification_code() -> ActionResult:
                logger.info("Agent requested LinkedIn verification code via IMAP")
                code = await asyncio.to_thread(fetch_linkedin_verification_code)
                if code:
                    return ActionResult(extracted_content=f"Verification code: {code}")
                return ActionResult(
                    extracted_content="Could not fetch verification code from email. Report CAPTCHA_BLOCKED.",
                    error="Verification code not found",
                )

            @tools.action(description=(
                "Click a radio button, checkbox, consent line or list row by its visible text, with a real "
                "browser click (React and Workday controls ignore plain clicks). Works when the option has no "
                "index in the element list. text: the option exactly as shown ('No', 'Evet', the full "
                "suggestion line). question: the question's text as shown on the page; needed when the same "
                "option appears under several questions, as Yes/No does. Only for options you can see."
            ))
            async def force_click_element(
                browser_session,
                text: str,
                question: str = "",
            ) -> ActionResult:
                page = await browser_session.get_current_page()
                if not page:
                    return ActionResult(extracted_content="No active page found")

                return await _force_click_evaluate_and_cdp(
                    browser_session, page, text, "", "force_click_element", question=question
                )

            @tools.action(description=LIST_PICK_DESCRIPTION)
            async def pick_from_list(browser_session, index: int, option: str) -> ActionResult:
                return await pick_option(SessionListOps(browser_session, tools.registry), index, option)

            _FIND_INPUT_JS = """(args) => {
                const label = (args.label || '').trim();
                const name = (args.name || '').trim();
                const labelClean = label.replace(/\\s*\\*\\s*$/, '').trim();
                const SELECTORS = [
                    'input:not([type="hidden"])', 'textarea', 'select',
                    '[role="combobox"]', '[role="searchbox"]', '[role="spinbutton"]',
                    '[role="textbox"]', '[contenteditable="true"]',
                    '[data-automation-id] input',
                    '[class*="select__input"]', '[class*="dropdown__input"]',
                    '[class*="MuiInput"] input', '[class*="MuiOutlinedInput"] input',
                    '[class*="MuiAutocomplete"] input',
                    '[class*="ant-select"] input', '[class*="ant-input"]',
                    '[class*="choices__input"]',
                    '[class*="mat-input"]', '[class*="mat-select"]',
                    'mat-select', 'input[matinput]', 'input[matInput]',
                    '[class*="v-select"] input', '[class*="v-text-field"] input',
                    '[class*="v-autocomplete"] input',
                    '[class*="el-input"] input', '[class*="el-select"] input',
                    '[class*="el-autocomplete"] input',
                    '[class*="p-autocomplete"] input', '[class*="p-dropdown"]',
                    '[class*="p-inputtext"]',
                    '[class*="multiselect__input"]',
                    '[class*="vs__search"]',
                    '[class*="selectize-input"] input',
                    '[class*="select2-search"] input',
                    '[class*="chosen-search"] input',
                    '[class*="tom-select"] input'
                ].join(', ');
                let input;

                function findNearInput(el) {
                    if (!el) return null;
                    let found = el.querySelector(SELECTORS);
                    if (found) return found;
                    let sib = el.nextElementSibling;
                    for (let i = 0; i < 5 && sib; i++) {
                        found = sib.querySelector(SELECTORS)
                            || (sib.matches && sib.matches(SELECTORS) ? sib : null);
                        if (found) return found;
                        sib = sib.nextElementSibling;
                    }
                    let prev = el.previousElementSibling;
                    for (let i = 0; i < 3 && prev; i++) {
                        found = prev.querySelector(SELECTORS)
                            || (prev.matches && prev.matches(SELECTORS) ? prev : null);
                        if (found) return found;
                        prev = prev.previousElementSibling;
                    }
                    const parent = el.closest(
                        '.form-group, .form-field, .form-row, .form-item, ' +
                        '[class*="field"], [class*="Field"], [class*="form-control"], ' +
                        '[data-automation-id], [class*="container"], [class*="wrapper"], ' +
                        '[class*="MuiFormControl"], [class*="MuiTextField"], ' +
                        '[class*="ant-form-item"], [class*="ant-row"], ' +
                        '[class*="mat-form-field"], [class*="mat-input"], ' +
                        '[class*="v-input"], [class*="v-field"], ' +
                        '[class*="el-form-item"], [class*="el-input"], ' +
                        '[class*="p-field"], [class*="p-float-label"], ' +
                        '[class*="FormField"], [class*="input-group"], ' +
                        '[class*="choices"], [class*="multiselect"], ' +
                        '[class*="vs__dropdown"], [class*="selectize-control"], ' +
                        '[class*="select2-container"], [class*="chosen-container"], ' +
                        '[class*="tom-select"], fieldset'
                    );
                    if (parent) {
                        found = parent.querySelector(SELECTORS);
                        if (found) return found;
                    }
                    return null;
                }

                function textMatchScore(text) {
                    const t = text.trim().replace(/\\s*\\*\\s*$/, '').replace(/\\s+/g, ' ');
                    const l = label.replace(/\\s+/g, ' ');
                    const lc = labelClean.replace(/\\s+/g, ' ');
                    if (t === l || t === lc) return 100;
                    if (t.includes(l) || t.includes(lc)) return 50;
                    if (l.includes(t) || lc.includes(t)) return 10;
                    return 0;
                }

                if (label) {
                    const labels = [...document.querySelectorAll('label')];
                    let bestScore = 0;
                    let match = null;
                    for (const lbl of labels) {
                        const score = textMatchScore(lbl.textContent);
                        if (score > bestScore) { bestScore = score; match = lbl; }
                    }
                    if (match) {
                        const forId = match.getAttribute('for');
                        if (forId) input = document.getElementById(forId);
                        if (!input) input = match.querySelector(SELECTORS);
                        if (!input) input = findNearInput(match);
                    }
                    if (!input) {
                        const allText = [...document.querySelectorAll(
                            'span, div, p, h3, h4, h5, strong, legend, dt, ' +
                            '[class*="label"], [class*="Label"]'
                        )];
                        let bestTextScore = 0;
                        let textEl = null;
                        for (const el of allText) {
                            if (el.children.length >= 4) continue;
                            const score = textMatchScore(el.textContent);
                            if (score > bestTextScore) { bestTextScore = score; textEl = el; }
                        }
                        if (textEl) input = findNearInput(textEl);
                    }
                    if (!input) input = document.querySelector(
                        `[aria-label*="${labelClean}"]`
                    );
                    if (!input) {
                        const allLabelled = document.querySelectorAll('[aria-labelledby]');
                        for (const el of allLabelled) {
                            const lblId = el.getAttribute('aria-labelledby');
                            const lblEl = lblId && document.getElementById(lblId);
                            if (lblEl && textMatchScore(lblEl.textContent) > 0) {
                                input = el; break;
                            }
                        }
                    }
                    if (input && !input.matches(SELECTORS)) {
                        const inner = input.querySelector(SELECTORS);
                        if (inner) input = inner;
                    }
                    if (!input) input = document.querySelector(
                        `input[placeholder*="${labelClean}"], textarea[placeholder*="${labelClean}"], ` +
                        `[role="combobox"][placeholder*="${labelClean}"], ` +
                        `[role="searchbox"][placeholder*="${labelClean}"], ` +
                        `[data-placeholder*="${labelClean}"]`
                    );
                }
                if (!input && name) {
                    input = document.querySelector(
                        `input[name*="${name}"], textarea[name*="${name}"], ` +
                        `select[name*="${name}"], [role="combobox"][name*="${name}"]`
                    );
                    if (!input) input = document.querySelector(
                        `[id*="${name}"][role="combobox"], [id*="${name}"][role="searchbox"], ` +
                        `input[id*="${name}"], textarea[id*="${name}"], select[id*="${name}"]`
                    );
                    if (!input) input = document.querySelector(
                        `[data-testid*="${name}"] input, [data-automation-id*="${name}"] input`
                    );
                }
                if (!input) return JSON.stringify({found: false});

                const cls = (input.classList || '').toString().toLowerCase();
                const isCombobox =
                    input.getAttribute('role') === 'combobox'
                    || input.getAttribute('role') === 'searchbox'
                    || input.getAttribute('aria-autocomplete') === 'list'
                    || input.getAttribute('aria-autocomplete') === 'both'
                    || input.getAttribute('aria-expanded') !== null
                    || input.getAttribute('aria-haspopup') === 'listbox'
                    || input.getAttribute('aria-haspopup') === 'true'
                    || input.getAttribute('list') !== null
                    || input.tagName === 'MAT-SELECT'
                    || cls.includes('select__input')
                    || cls.includes('dropdown__input')
                    || cls.includes('autocomplete')
                    || cls.includes('typeahead')
                    || cls.includes('combobox')
                    || cls.includes('choices__input')
                    || cls.includes('react-select')
                    || cls.includes('ant-select')
                    || cls.includes('muiautocomplete')
                    || cls.includes('mat-select')
                    || cls.includes('mat-autocomplete')
                    || cls.includes('v-select')
                    || cls.includes('v-autocomplete')
                    || cls.includes('el-select')
                    || cls.includes('el-autocomplete')
                    || cls.includes('p-autocomplete')
                    || cls.includes('p-dropdown')
                    || cls.includes('multiselect__input')
                    || cls.includes('vs__search')
                    || cls.includes('selectize-input')
                    || cls.includes('select2-search')
                    || cls.includes('chosen-search')
                    || cls.includes('tom-select')
                    || (input.closest && (
                        input.closest('[class*="autocomplete"]')
                        || input.closest('[class*="Autocomplete"]')
                        || input.closest('[class*="react-select"]')
                        || input.closest('[class*="combobox"]')
                        || input.closest('[class*="typeahead"]')
                        || input.closest('[class*="dropdown__control"]')
                        || input.closest('[class*="select__control"]')
                        || input.closest('[class*="mat-form-field"]')
                        || input.closest('[class*="mat-autocomplete"]')
                        || input.closest('[class*="v-select"]')
                        || input.closest('[class*="v-autocomplete"]')
                        || input.closest('[class*="v-combobox"]')
                        || input.closest('[class*="el-select"]')
                        || input.closest('[class*="el-autocomplete"]')
                        || input.closest('[class*="p-autocomplete"]')
                        || input.closest('[class*="p-dropdown"]')
                        || input.closest('[class*="multiselect"]')
                        || input.closest('[class*="vs__dropdown"]')
                        || input.closest('[class*="selectize-control"]')
                        || input.closest('[class*="select2-container"]')
                        || input.closest('[class*="chosen-container"]')
                        || input.closest('[class*="tom-select"]')
                        || input.closest('[data-automation-id*="combobox"]')
                    ) !== null);
                const isSelect = input.tagName === 'SELECT';
                input.scrollIntoView({block: 'center'});
                input.focus();
                input.click();
                return JSON.stringify({
                    found: true, tag: input.tagName,
                    name: input.name || '', id: input.id || '',
                    type: input.type || '',
                    isCombobox: isCombobox,
                    isSelect: isSelect
                });
            }"""

            async def _cdp_clear_field(browser_session, page):
                """Select all and delete the current field content."""
                cdp_session = await browser_session.get_or_create_cdp_session()
                client = cdp_session.cdp_client
                sid = cdp_session.session_id
                await page.evaluate("() => document.activeElement && document.execCommand('selectAll')")
                await client.send_raw(
                    "Input.dispatchKeyEvent",
                    {"type": "keyDown", "key": "Delete", "code": "Delete",
                     "windowsVirtualKeyCode": 46, "nativeVirtualKeyCode": 46},
                    session_id=sid,
                )
                await client.send_raw(
                    "Input.dispatchKeyEvent",
                    {"type": "keyUp", "key": "Delete", "code": "Delete",
                     "windowsVirtualKeyCode": 46, "nativeVirtualKeyCode": 46},
                    session_id=sid,
                )
                import asyncio as _aio
                await _aio.sleep(0.1)

            async def _cdp_type(browser_session, page, text):
                """Clear field and insert text all at once via CDP (fast, for plain inputs)."""
                await _cdp_clear_field(browser_session, page)
                cdp_session = await browser_session.get_or_create_cdp_session()
                client = cdp_session.cdp_client
                sid = cdp_session.session_id
                await client.send_raw(
                    "Input.insertText", {"text": text}, session_id=sid,
                )
                await page.evaluate("""() => {
                    const el = document.activeElement;
                    if (!el) return;
                    el.dispatchEvent(new Event('input', {bubbles: true}));
                    el.dispatchEvent(new Event('change', {bubbles: true}));
                }""")

            async def _cdp_type_char_by_char(browser_session, page, text, delay_ms=40, clear=True):
                """Type text character-by-character via CDP key events.
                Mimics Playwright's type() method exactly: keyDown(text) → char → keyUp.
                The keyDown event with `text` param inserts the character (trusted event),
                the `char` event provides keypress notification for frameworks like React Select."""
                if clear:
                    await _cdp_clear_field(browser_session, page)
                cdp_session = await browser_session.get_or_create_cdp_session()
                client = cdp_session.cdp_client
                sid = cdp_session.session_id
                import asyncio as _aio
                for ch in text:
                    await client.send_raw(
                        "Input.dispatchKeyEvent",
                        {"type": "keyDown", "key": ch, "code": "",
                         "text": ch, "unmodifiedText": ch},
                        session_id=sid,
                    )
                    await client.send_raw(
                        "Input.dispatchKeyEvent",
                        {"type": "char", "key": ch, "code": "",
                         "text": ch, "unmodifiedText": ch},
                        session_id=sid,
                    )
                    await client.send_raw(
                        "Input.dispatchKeyEvent",
                        {"type": "keyUp", "key": ch, "code": ""},
                        session_id=sid,
                    )
                    if delay_ms > 0:
                        await _aio.sleep(delay_ms / 1000)

            async def _cdp_key_tap(browser_session, key: str, code: str, vk: int) -> None:
                """Single key press via CDP (for LinkedIn typeahead when option rows are not hit-testable)."""
                cdp_session = await browser_session.get_or_create_cdp_session()
                client = cdp_session.cdp_client
                sid = cdp_session.session_id
                await client.send_raw(
                    "Input.dispatchKeyEvent",
                    {
                        "type": "keyDown",
                        "key": key,
                        "code": code,
                        "windowsVirtualKeyCode": vk,
                        "nativeVirtualKeyCode": vk,
                    },
                    session_id=sid,
                )
                await client.send_raw(
                    "Input.dispatchKeyEvent",
                    {
                        "type": "keyUp",
                        "key": key,
                        "code": code,
                        "windowsVirtualKeyCode": vk,
                        "nativeVirtualKeyCode": vk,
                    },
                    session_id=sid,
                )

            async def _linkedin_typeahead_keyboard_pick(
                browser_session,
                page,
                input_id: str,
                log_prefix: str,
            ):
                import asyncio as _aio

                logger.info("%s: keyboard fallback after CDP row click failed", log_prefix)
                if input_id:
                    await page.evaluate(
                        """(id) => {
                            const el = document.getElementById(id);
                            if (el) { el.focus(); try { el.click(); } catch (e) {} }
                        }""",
                        input_id,
                    )
                await _aio.sleep(0.35)
                await _cdp_key_tap(browser_session, "ArrowDown", "ArrowDown", 40)
                await _aio.sleep(0.22)
                await _cdp_key_tap(browser_session, "Enter", "Enter", 13)
                await _aio.sleep(0.4)
                msg = (
                    f"{log_prefix}: sent ArrowDown+Enter on the focused combobox — LinkedIn often renders "
                    f"suggestions in a layer that CDP coordinate clicks miss. Check the next screenshot: if the "
                    f"location error persists, use click(index) on a visible [role=option] line or re-run with a "
                    f"different option_match_text matching the list."
                )
                return ActionResult(extracted_content=msg)

            @tools.action(description=(
                "LinkedIn Easy Apply: fills any single-typeahead combobox (role=combobox) in one step — Location "
                "(city), School, Company, etc. Same tool for all. Finds the input by id_contains (fragment of the "
                "dynamic id, e.g. 'single-typeahead-entity' or 'location-GEO-LOCATION') and/or label_substring. "
                "Types search_text with trusted key events, waits, then CDP-clicks the row matching option_match_text. "
                "If the row cannot be clicked (portal/Shadow DOM), automatically tries ArrowDown+Enter on the focused "
                "combobox. Optional pick_fallback if the first text match fails."
            ))
            async def fill_linkedin_typeahead(
                browser_session,
                label_substring: str = "",
                search_text: str = "",
                option_match_text: str = "",
                id_contains: str = "",
                pick_fallback: str = "",
            ) -> ActionResult:
                page = await browser_session.get_current_page()
                if not page:
                    return ActionResult(extracted_content="No active page found")
                label_substring = (label_substring or "").strip()
                search_text = (search_text or "").strip()
                option_match_text = (option_match_text or "").strip()
                id_contains = (id_contains or "").strip()
                pick_fallback = (pick_fallback or "").strip()
                if not label_substring and not id_contains:
                    return ActionResult(
                        extracted_content=(
                            "fill_linkedin_typeahead: pass label_substring (e.g. 'Location (city)' or 'School') "
                            "and/or id_contains (e.g. 'location-GEO-LOCATION')."
                        )
                    )
                if not search_text or not option_match_text:
                    return ActionResult(
                        extracted_content="fill_linkedin_typeahead: search_text and option_match_text are required."
                    )
                import json as _json
                import asyncio as _aio

                raw = await page.evaluate(
                    LINKEDIN_TYPEAHEAD_INPUT_FIND_JS,
                    {"labelSubstring": label_substring, "idContains": id_contains},
                )
                info = _json.loads(raw) if isinstance(raw, str) else (raw or {})
                if not info.get("found"):
                    return ActionResult(
                        extracted_content=(
                            f"fill_linkedin_typeahead: combobox not found for "
                            f"label={label_substring!r} id_contains={id_contains!r} (open Easy Apply modal?)."
                        )
                    )
                _id = (info.get("id") or "").strip()
                if _id:
                    await page.evaluate(
                        """(id) => {
                            const el = document.getElementById(id);
                            if (el) { el.focus(); try { el.click(); } catch (e) {} }
                        }""",
                        _id,
                    )
                await _cdp_type_char_by_char(browser_session, page, search_text, delay_ms=38, clear=True)
                await _aio.sleep(2.2)
                log = "fill_linkedin_typeahead"
                res = await _force_click_evaluate_and_cdp(
                    browser_session, page, option_match_text, "", log
                )
                out = str(res.extracted_content or "")
                bad = _pick_failed(out)
                if not bad:
                    return res
                if "," in option_match_text:
                    alt = option_match_text.split(",")[0].strip()
                    if alt and alt.lower() != option_match_text.lower():
                        await _aio.sleep(0.5)
                        res = await _force_click_evaluate_and_cdp(
                            browser_session, page, alt, "", f"{log}_retry_segment"
                        )
                        out2 = str(res.extracted_content or "")
                        bad2 = _pick_failed(out2)
                        if not bad2:
                            return res
                if pick_fallback and pick_fallback.lower() not in (
                    option_match_text.lower(),
                    (option_match_text.split(",")[0].strip().lower() if "," in option_match_text else ""),
                ):
                    await _aio.sleep(0.5)
                    res = await _force_click_evaluate_and_cdp(
                        browser_session, page, pick_fallback, "", f"{log}_fallback"
                    )
                    out_fb = str(res.extracted_content or "")
                    bad_fb = _pick_failed(out_fb)
                    if not bad_fb:
                        return res

                return await _linkedin_typeahead_keyboard_pick(
                    browser_session, page, _id, log
                )

            @tools.action(description=(
                "Fill a text input field by its visible label text (e.g. 'Soyadı', 'E-posta'). "
                "Finds the field by label, clears it, and types the value via CDP (trusted events). "
                "Works with plain inputs, textareas, contenteditable, date/number inputs, "
                "React, Angular, Vue, Svelte, and Workday fields. "
                "No element index needed. PREFERRED for plain text inputs. "
                "Refuses combobox/autocomplete fields — use input + click option instead. "
                "If label doesn't match, pass the input's name attribute instead."
            ))
            async def fill_text_field(
                browser_session,
                label: str = "",
                name: str = "",
                value: str = "",
            ) -> ActionResult:
                page = await browser_session.get_current_page()
                if not page:
                    return ActionResult(extracted_content="No active page found")
                try:
                    if (
                        profile.email
                        and _label_suggests_email(label, name)
                        and _is_masked_email_placeholder(value)
                    ):
                        logger.info(
                            "fill_text_field: replacing masked email placeholder with profile email"
                        )
                        value = profile.email
                    import json as _json
                    raw = await page.evaluate(_FIND_INPUT_JS, {"label": label, "name": name})
                    info = _json.loads(raw) if isinstance(raw, str) else (raw or {})
                    if not info.get("found"):
                        msg = f"Field not found: label='{label}', name='{name}'"
                        logger.warning("fill_text_field: %s", msg)
                        return ActionResult(extracted_content=msg)

                    if info.get("isCombobox"):
                        msg = (
                            "This field is a combobox/autocomplete (LinkedIn city, school, etc.). "
                            "Do NOT use fill_text_field. On LinkedIn Easy Apply use fill_linkedin_typeahead(...) "
                            "with label_substring, search_text, option_match_text, and optional id_contains. "
                            "Otherwise: (1) focus; "
                            "(2) 'input' with a short search string; (3) click(index=N) on [role=option] OR "
                            "force_click_element with the EXACT visible line. "
                            "If force_click_element fails twice, use click(index) on the option."
                        )
                        logger.info("fill_text_field: rejected combobox label=%r", label)
                        return ActionResult(extracted_content=msg)

                    input_type_early = (info.get("type") or "").lower()
                    if input_type_early in ("checkbox", "radio"):
                        msg = (
                            f"Resolved control is type={input_type_early}, not a text field. "
                            "Use click or force_click_element on the visible label/option."
                        )
                        logger.warning("fill_text_field: %s", msg)
                        return ActionResult(extracted_content=msg)

                    if info.get("isSelect"):
                        select_js = """(args) => {
                            const el = document.activeElement;
                            if (!el || el.tagName !== 'SELECT') return 'NOT_SELECT';
                            const val = args.value.toLowerCase();
                            for (const opt of el.options) {
                                if (opt.text.toLowerCase().includes(val) ||
                                    opt.value.toLowerCase().includes(val)) {
                                    el.value = opt.value;
                                    el.dispatchEvent(new Event('change', {bubbles: true}));
                                    return 'Selected: ' + opt.text;
                                }
                            }
                            el.value = args.value;
                            el.dispatchEvent(new Event('change', {bubbles: true}));
                            return 'Set value: ' + args.value;
                        }"""
                        result = await page.evaluate(select_js, {"value": value})
                        msg = f"fill_text_field(select): label='{label}' → {result}"
                        logger.info(msg)
                        return ActionResult(extracted_content=msg)

                    tag = info.get("tag", "").upper()
                    input_type = info.get("type", "").lower()

                    if tag == "DIV" or info.get("tag", "") in ("DIV", "SPAN", "P"):
                        await page.evaluate("""(args) => {
                            const el = document.activeElement;
                            if (el) {
                                el.textContent = args.value;
                                el.dispatchEvent(new Event('input', {bubbles: true}));
                                el.dispatchEvent(new Event('change', {bubbles: true}));
                            }
                        }""", {"value": value})
                    elif input_type in ("date", "datetime-local", "month", "week", "time"):
                        await page.evaluate("""(args) => {
                            const el = document.activeElement;
                            if (!el) return;
                            const proto = Object.getOwnPropertyDescriptor(
                                window.HTMLInputElement.prototype, 'value'
                            );
                            if (proto && proto.set) proto.set.call(el, args.value);
                            else el.value = args.value;
                            el.dispatchEvent(new Event('input', {bubbles: true}));
                            el.dispatchEvent(new Event('change', {bubbles: true}));
                        }""", {"value": value})
                    else:
                        await _cdp_type(browser_session, page, value)

                    _fid = (info.get("id") or "").strip()
                    actual = await page.evaluate(
                        """(args) => {
                        const id = args.id || '';
                        let el = id ? document.getElementById(id) : null;
                        if (!el) el = document.activeElement;
                        if (!el) return '';
                        let val = '';
                        if (el.value !== undefined && el.value !== null) {
                            val = String(el.value);
                        } else {
                            val = (el.textContent || '');
                        }
                        val = val.trim();
                        el.dispatchEvent(new Event('input', {bubbles: true}));
                        el.dispatchEvent(new Event('change', {bubbles: true}));
                        el.dispatchEvent(new Event('blur', {bubbles: true}));
                        el.dispatchEvent(new FocusEvent('focusout', {bubbles: true}));
                        return val;
                    }""",
                        {"id": _fid},
                    )
                    _disp = str(actual)[:80] if str(actual).strip() else "(empty)"
                    msg = (
                        f"Filled {info.get('tag','')} (label='{label}', name='{info.get('name','')}') "
                        f"with '{value}' (actual='{_disp}')"
                    )
                    logger.info("fill_text_field: %s", msg)
                    return ActionResult(extracted_content=msg)
                except Exception as e:
                    msg = f"fill_text_field error: {e}"
                    logger.warning(msg)
                    return ActionResult(extracted_content=msg)

            _CLICK_OPTION_JS = """(args) => {
                const val = args.value.toLowerCase().trim();
                const OPTION_SELECTORS = [
                    '[role="option"]',
                    '[role="listbox"] li',
                    'ul[role="listbox"] > li',
                    '[role="listbox"] > div',
                    '[role="presentation"] li',
                    '[role="menu"] li',
                    '[role="menu"] [role="menuitem"]',
                    'div[data-automation-id*="promptOption"]',
                    '[data-automation-id*="selectOption"]',
                    '[data-automation-id*="option"]',
                    '.css-1dimb5e-option',
                    '[class*="dropdown__option"]',
                    '[class*="select__option"]',
                    '[class*="option"]:not([class*="optionList"])',
                    '[class*="Option"]:not([class*="OptionList"])',
                    '[class*="suggestion"]',
                    '[class*="Suggestion"]',
                    '[class*="dropdown-item"]',
                    '[class*="dropdown__item"]',
                    '[class*="DropdownItem"]',
                    '[class*="menu-item"]',
                    '[class*="MenuItem"]',
                    '[class*="list-item"]',
                    '[class*="ListItem"]',
                    '[class*="autocomplete"] li',
                    '[class*="Autocomplete"] li',
                    '[class*="typeahead"] li',
                    '[class*="Typeahead"] li',
                    '[class*="choices__item--selectable"]',
                    '[class*="ant-select-item"]',
                    '[class*="ant-select-item-option"]',
                    '[class*="MuiAutocomplete-option"]',
                    'mat-option', '[class*="mat-option"]',
                    '[class*="mat-autocomplete"] [class*="mat-option"]',
                    '[class*="cdk-option"]',
                    '[class*="v-list-item"]',
                    '[class*="v-list-item__title"]',
                    '[class*="menuable__content"] [class*="v-list-item"]',
                    '.el-select-dropdown__item',
                    '[class*="el-autocomplete-suggestion"] li',
                    '[class*="el-select-dropdown"] li',
                    '[class*="p-autocomplete-item"]',
                    '[class*="p-autocomplete-panel"] li',
                    '[class*="p-dropdown-item"]',
                    '[class*="p-dropdown-items"] li',
                    '[class*="p-listbox-item"]',
                    '[class*="multiselect__element"]',
                    '[class*="multiselect__option"]',
                    '[class*="vs__dropdown-option"]',
                    '[class*="selectize-dropdown"] [class*="option"]',
                    '.select2-results__option',
                    '[class*="select2-results"] li',
                    '.chosen-results li',
                    '.ts-dropdown [class*="option"]',
                    '[class*="tom-select"] [class*="option"]',
                    '[class*="headlessui"] [role="option"]',
                    '[class*="Listbox"] [role="option"]',
                    '[class*="downshift"] li',
                    'datalist option',
                    'ul.ui-autocomplete li',
                    '.tt-suggestion',
                    '.pac-item',
                    '.awesomplete li',
                    '[class*="algolia"] [class*="hit"]',
                    '[class*="aa-Item"]'
                ].join(', ');

                const options = document.querySelectorAll(OPTION_SELECTORS);

                let exact = null;
                let startsWith = null;
                let includes = null;

                for (const opt of options) {
                    if (opt.offsetParent === null && !opt.closest('[role="listbox"]')) continue;
                    const txt = (opt.textContent || '').toLowerCase().trim();
                    if (!txt) continue;
                    if (txt === val) { exact = opt; break; }
                    if (!startsWith && txt.startsWith(val)) startsWith = opt;
                    if (!includes && txt.includes(val)) includes = opt;
                }

                const pick = exact || startsWith || includes;
                if (pick) {
                    pick.scrollIntoView({block: 'center'});
                    pick.dispatchEvent(new MouseEvent('mousedown', {bubbles: true, cancelable: true}));
                    pick.dispatchEvent(new MouseEvent('mouseup', {bubbles: true, cancelable: true}));
                    pick.click();
                    return 'Selected: ' + pick.textContent.trim().substring(0, 80);
                }

                const dropdownContainers = document.querySelectorAll(
                    '[role="listbox"], [class*="dropdown__menu"], [class*="select__menu"], ' +
                    '[class*="dropdown-menu"], [class*="autocomplete-panel"], ' +
                    '[class*="mat-autocomplete-panel"], [class*="cdk-overlay"], ' +
                    '[class*="v-menu__content"], [class*="el-select-dropdown"], ' +
                    '[class*="el-autocomplete-suggestion"], ' +
                    '[class*="p-autocomplete-panel"], [class*="p-dropdown-panel"], ' +
                    '[class*="vs__dropdown-menu"], [class*="multiselect__content"], ' +
                    '[class*="selectize-dropdown"], [class*="select2-results"], ' +
                    '[class*="chosen-results"], [class*="ts-dropdown"], ' +
                    '.ui-autocomplete, .tt-menu, .pac-container, ' +
                    '[class*="headlessui"][role="listbox"]'
                );
                for (const container of dropdownContainers) {
                    if (container.offsetParent === null && !container.closest('[role="listbox"]')) continue;
                    const items = container.querySelectorAll('div, li, span, [role="option"]');
                    for (const fb of items) {
                        const txt = (fb.textContent || '').toLowerCase().trim();
                        if (txt && txt.includes(val) && fb.children.length < 5) {
                            fb.scrollIntoView({block: 'center'});
                            fb.click();
                            return 'Selected (fallback): ' + fb.textContent.trim().substring(0, 80);
                        }
                    }
                }
                return 'NO_SUGGESTIONS';
            }"""

            @tools.action(description=(
                "Select a value from a native HTML <select> dropdown by label. "
                "Only works for native <select> elements — NOT for React Select, "
                "custom dropdowns, or autocomplete fields. "
                "For custom dropdowns (React Select, etc.), use the 'input' action to type "
                "and then 'click' the matching option from the screenshot."
            ))
            async def native_select(
                browser_session,
                label: str = "",
                name: str = "",
                value: str = "",
            ) -> ActionResult:
                page = await browser_session.get_current_page()
                if not page:
                    return ActionResult(extracted_content="No active page found")
                try:
                    import json as _json
                    raw = await page.evaluate(_FIND_INPUT_JS, {"label": label, "name": name})
                    info = _json.loads(raw) if isinstance(raw, str) else (raw or {})
                    if not info.get("found"):
                        return ActionResult(
                            extracted_content=f"native_select: field not found: label='{label}', name='{name}'"
                        )
                    if not info.get("isSelect"):
                        return ActionResult(
                            extracted_content=f"native_select: field is not a <select> element. "
                            f"Use 'input' action to type into the field, then 'click' the option."
                        )
                    select_js = """(args) => {
                        const el = document.activeElement;
                        if (!el || el.tagName !== 'SELECT') return 'NOT_SELECT';
                        const val = args.value.toLowerCase();
                        for (const opt of el.options) {
                            if (opt.text.toLowerCase().includes(val) ||
                                opt.value.toLowerCase().includes(val)) {
                                el.value = opt.value;
                                el.dispatchEvent(new Event('change', {bubbles: true}));
                                return 'Selected: ' + opt.text;
                            }
                        }
                        return 'NO_MATCH';
                    }"""
                    result = await page.evaluate(select_js, {"value": value})
                    msg = f"native_select(label='{label}', value='{value}'): {result}"
                    logger.info(msg)
                    return ActionResult(extracted_content=msg)
                except Exception as e:
                    msg = f"native_select error: {e}"
                    logger.warning(msg)
                    return ActionResult(extracted_content=msg)

            @tools.action(description=(
                "Set a form field value using JavaScript. Works for hidden inputs, "
                "native <select> elements, date/time/range/color inputs, contenteditable divs, "
                "custom dropdowns, checkboxes, radio buttons, and any element with a value property. "
                "Provide a CSS selector and the value to set. "
                "For checkboxes/radios, pass 'true'/'false' to check/uncheck. "
                "Do NOT use for visible text inputs — use fill_text_field instead."
            ))
            async def set_form_value(
                browser_session,
                selector: str,
                value: str,
            ) -> ActionResult:
                page = await browser_session.get_current_page()
                if not page:
                    return ActionResult(extracted_content="No active page found")
                js = """(args) => {
                    const el = document.querySelector(args.selector);
                    if (!el) return 'Element not found: ' + args.selector;
                    const tag = el.tagName.toUpperCase();
                    const type = (el.type || '').toLowerCase();

                    if (type === 'checkbox' || type === 'radio') {
                        const want = args.value === 'true' || args.value === '1';
                        if (el.checked !== want) {
                            el.checked = want;
                            el.click();
                        }
                        el.dispatchEvent(new Event('change', {bubbles: true}));
                        return 'Toggled ' + type + ' to ' + el.checked;
                    }

                    if (el.getAttribute('contenteditable') === 'true') {
                        el.focus();
                        el.textContent = args.value;
                        el.dispatchEvent(new Event('input', {bubbles: true}));
                        el.dispatchEvent(new Event('change', {bubbles: true}));
                        return 'Set contenteditable to: ' + args.value;
                    }

                    if (tag === 'SELECT') {
                        const val = args.value.toLowerCase();
                        let matched = false;
                        for (const opt of el.options) {
                            if (opt.value === args.value || opt.text === args.value
                                || opt.text.toLowerCase().includes(val)
                                || opt.value.toLowerCase().includes(val)) {
                                el.value = opt.value;
                                matched = true;
                                break;
                            }
                        }
                        if (!matched) el.value = args.value;
                        el.dispatchEvent(new Event('change', {bubbles: true}));
                        return 'Selected: ' + el.options[el.selectedIndex]?.text || args.value;
                    }

                    const protos = {
                        'TEXTAREA': window.HTMLTextAreaElement.prototype,
                        'INPUT': window.HTMLInputElement.prototype,
                    };
                    const proto = protos[tag] || window.HTMLInputElement.prototype;
                    const nativeSet = Object.getOwnPropertyDescriptor(proto, 'value');
                    if (nativeSet && nativeSet.set) {
                        nativeSet.set.call(el, args.value);
                    } else {
                        el.value = args.value;
                    }
                    if (el.setAttribute) el.setAttribute('value', args.value);

                    el.dispatchEvent(new Event('focus', {bubbles: true}));
                    el.dispatchEvent(new Event('input', {bubbles: true}));
                    el.dispatchEvent(new Event('change', {bubbles: true}));
                    el.dispatchEvent(new Event('blur', {bubbles: true}));
                    el.dispatchEvent(new FocusEvent('focusout', {bubbles: true}));
                    return 'Set ' + tag + '[type=' + type + '] to: ' + args.value;
                }"""
                result = await page.evaluate(js, {"selector": selector, "value": value})
                logger.info("set_form_value result: %s", result)
                return ActionResult(extracted_content=str(result))

            bp_kwargs: dict = dict(
                headless=settings.headless,
                extra_chromium_args=_LAUNCH_ARGS,
                user_agent=_USER_AGENT,
                viewport={"width": 1280, "height": 800},
                # Iframes (ATS / Appcast-style embeds): same knobs as browser-use apply_to_job Browser(...)
                cross_origin_iframes=settings.browser_use_cross_origin_iframes,
                max_iframes=settings.browser_use_max_iframes,
                max_iframe_depth=settings.browser_use_max_iframe_depth,
                # Slightly more stable than library defaults on SPAs (LinkedIn, Workday-like flows)
                minimum_wait_page_load_time=settings.browser_use_min_wait_page_load_time,
                wait_for_network_idle_page_load_time=settings.browser_use_wait_network_idle_page_load_time,
                wait_between_actions=settings.browser_use_wait_between_actions,
                accept_downloads=settings.browser_use_accept_downloads,
            )
            if SESSION_PATH.exists():
                bp_kwargs["storage_state"] = str(SESSION_PATH)
                bp_kwargs["user_data_dir"] = None
                logger.info("Loading saved LinkedIn session for agent")

            browser_profile = BrowserProfile(**bp_kwargs)
            cv_abs = str(Path(profile.cv_path).resolve())

            SCREENSHOT_DIR.mkdir(exist_ok=True)

            loop_watchdog: ActionLoopWatchdog | None = None
            result = None
            final_result = ""

            wd = ActionLoopWatchdog(
                window_size=settings.agent_loop_window_actions,
                max_identical_in_window=settings.agent_loop_max_identical_in_window,
                max_consecutive_identical=settings.agent_loop_max_consecutive_identical,
                missing_index_window=settings.agent_missing_index_window,
            )
            loop_watchdog = wd

            agent_holder: list = [None]
            mid_run_prompt_injected: list = [False]
            browser_loop_stop: list[str | None] = [None]
            sign_in_stop: list[str | None] = [None]

            def _step_cb_factory(watchdog: ActionLoopWatchdog):
                def _on_agent_step(_browser_state_summary, model_output, _n_steps: int) -> None:
                    if settings.agent_loop_watchdog_enabled:
                        ag = agent_holder[0]
                        watchdog.record_model_output(model_output)
                        # The callback runs before this step's actions: last_result is the previous step's.
                        watchdog.record_results(getattr(getattr(ag, "state", None), "last_result", None))
                        if watchdog.idle_streak == settings.agent_idle_steps_nudge and ag is not None:
                            if _add_context(ag, AGENT_IDLE_PROMPT):
                                logger.info("Idle reminder injected after %d steps of only scrolling/waiting",
                                            watchdog.idle_streak)
                        if (watchdog.missing_index_hit_now
                                and watchdog.missing_index_recent == settings.agent_missing_index_nudge
                                and ag is not None):
                            if _add_context(ag, AGENT_MISSING_INDEX_PROMPT):
                                logger.info("Missing-index reminder injected after %d recent steps",
                                            watchdog.missing_index_recent)
                    if not settings.agent_loop_mid_run_prompt_enabled:
                        return
                    if mid_run_prompt_injected[0]:
                        return
                    ag = agent_holder[0]
                    if ag is None:
                        return
                    try:
                        ag_settings = getattr(ag, "settings", None)
                        if ag_settings is not None and not getattr(
                            ag_settings, "loop_detection_enabled", True
                        ):
                            return
                        ld = getattr(getattr(ag, "state", None), "loop_detector", None)
                        if ld is None:
                            return
                        # Same condition browser-use uses in _inject_loop_detection_nudge (prepare_context).
                        nudge = ld.get_nudge_message()
                        if not nudge:
                            return
                        from browser_use.llm.messages import UserMessage

                        mm = getattr(ag, "_message_manager", None)
                        if mm is not None and hasattr(mm, "_add_context_message"):
                            mm._add_context_message(
                                UserMessage(content=AGENT_LOOP_MID_RUN_PROMPT)
                            )
                            mid_run_prompt_injected[0] = True
                            logger.info(
                                "Mid-run loop prompt injected (browser-use loop nudge: "
                                "repetition=%s, stagnation=%s)",
                                getattr(ld, "max_repetition_count", 0),
                                getattr(ld, "consecutive_stagnant_pages", 0),
                            )
                        else:
                            logger.warning(
                                "Mid-run loop prompt not injected: no _message_manager._add_context_message "
                                "(loop nudge was set: repetition=%s, stagnation=%s)",
                                getattr(ld, "max_repetition_count", 0),
                                getattr(ld, "consecutive_stagnant_pages", 0),
                            )
                    except Exception as e:
                        logger.warning("Mid-run loop prompt inject failed: %s", e)

                return _on_agent_step

            def _should_stop_factory(watchdog: ActionLoopWatchdog):
                async def _should_stop_loop() -> bool:
                    ag = agent_holder[0]
                    # Before every step and every action, so 'Allow' on LinkedIn's consent page is never pressed.
                    if sign_in_stop[0] is None and (reason := await sign_in_stop_reason(ag)):
                        sign_in_stop[0] = reason
                        logger.warning("Agent stopped: %s", reason)
                    if sign_in_stop[0]:
                        return True
                    if ag is not None:
                        ld = getattr(getattr(ag, "state", None), "loop_detector", None)
                        if ld is not None:
                            rep = int(getattr(ld, "max_repetition_count", 0) or 0)
                            stag = int(getattr(ld, "consecutive_stagnant_pages", 0) or 0)
                            if (
                                rep >= BROWSER_LOOP_STOP_REPETITION
                                or stag >= BROWSER_LOOP_STOP_STAGNATION
                            ):
                                if browser_loop_stop[0] is None:
                                    browser_loop_stop[0] = (
                                        f"repetition={rep}, stagnation={stag}"
                                    )
                                    logger.warning(
                                        "Browser-use loop threshold (repetition>=%s or stagnation>=%s): %s; "
                                        "stopping agent",
                                        BROWSER_LOOP_STOP_REPETITION,
                                        BROWSER_LOOP_STOP_STAGNATION,
                                        browser_loop_stop[0],
                                    )
                                return True
                    if not settings.agent_loop_watchdog_enabled:
                        return False
                    idle = (idle_stop_reason(watchdog.idle_streak, settings.agent_idle_steps_stop)
                            or missing_index_stop_reason(watchdog.missing_index_recent,
                                                         settings.agent_missing_index_stop))
                    if idle:
                        if browser_loop_stop[0] is None:
                            browser_loop_stop[0] = idle
                            logger.warning("Agent stopped: %s", idle)
                        return True
                    if not settings.agent_loop_hard_stop:
                        return False
                    return watchdog.should_stop_now()

                return _should_stop_loop

            agent_kwargs: dict = dict(
                task=task_prompt,
                llm=llm,
                browser_profile=browser_profile,
                tools=tools,
                available_file_paths=[cv_abs, *letter_file_paths(context)],
                save_conversation_path=str(SCREENSHOT_DIR / "agent_conversation.json"),
                max_steps=MAX_AGENT_STEPS,
                max_actions_per_step=settings.agent_max_actions_per_step,
                llm_timeout=settings.agent_step_timeout_s,
                loop_detection_enabled=True,
                # The judge grades against the task's whole field list, not the form; its verdict is unused.
                use_judge=False,
                register_new_step_callback=_step_cb_factory(wd),
                register_should_stop_callback=_should_stop_factory(wd),
                sensitive_data=agent_sensitive_data(profile, settings.linkedin_password or ""),
            )
            logger.info(
                "Agent is not domain-locked on purpose (every employer has its own site); the LinkedIn "
                "password is scoped to linkedin.com; private values go only into form actions and reach the "
                "model's text only as placeholders (screenshots can show them once typed)"
            )
            # Booleans only: why a field may show the district placeholder after the address was typed.
            logger.info("Private values: %s", private_value_shapes(profile))

            # browser-use logs the whole task: keep the letter and the per-job folder out of the logs.
            with documents_kept_out_of_logs(context, profile.cv_path, settings.cv_path):
                agent = Agent(**agent_kwargs)
                agent_holder[0] = agent
                try:
                    result = await asyncio.wait_for(
                        agent.run(), timeout=settings.agent_timeout_s
                    )
                finally:
                    # Into the encrypted debug bundle after the run (src/debug_bundle.py).
                    keep_step_screenshots(agent, SCREENSHOT_DIR / "steps", time.strftime("%Y%m%d-%H%M%S"))

                raw_final = (
                    result.final_result()
                    if result is not None and hasattr(result, "final_result")
                    else (str(result) if result is not None else "")
                )
                # browser-use may return None when the run stops on LLM 503 / consecutive failures — do not treat as success.
                final_result_str = ("" if raw_final is None else str(raw_final)).strip()
                logger.info("Agent completed: %s", raw_final if raw_final is not None else "(no final_result)")

            if sign_in_stop[0]:
                return ApplyResult(success=False, message=f"login_required:{sign_in_stop[0]}", adapter_used=self.name)

            if browser_loop_stop[0]:
                return ApplyResult(
                    success=False,
                    message=f"browser_loop_detected:{browser_loop_stop[0]}",
                    adapter_used=self.name,
                )

            if result is None or loop_watchdog is None:
                return ApplyResult(
                    success=False,
                    message="Agent produced no result",
                    adapter_used=self.name,
                )

            if not final_result_str:
                return ApplyResult(
                    success=False,
                    message="Agent stopped without a final result (e.g. LLM errors or early abort)",
                    adapter_used=self.name,
                )

            result_text = final_result_str.lower()

            if (
                settings.agent_loop_watchdog_enabled
                and settings.agent_loop_hard_stop
                and loop_watchdog.stop_reason
                and "application_submitted" not in result_text
            ):
                return ApplyResult(
                    success=False,
                    message=f"loop_detected:{loop_watchdog.stop_reason}",
                    adapter_used=self.name,
                )

            if "application_submitted" in result_text:
                return ApplyResult(
                    success=True,
                    message=final_result_str[:500],
                    adapter_used=self.name,
                )

            from .agent_outcome import agent_success, model_actions, unconfirmed_reason, unknown_outcome_message

            unconfirmed = unconfirmed_reason(final_result_str, model_actions(result))
            if unconfirmed:
                return ApplyResult(success=False, message=f"unconfirmed: {unconfirmed}", adapter_used=self.name)

            if "captcha" in result_text:
                return ApplyResult(
                    success=False,
                    message="captcha detected by agent",
                    adapter_used=self.name,
                )

            if "login_required" in result_text:
                detail = (
                    final_result_str.split("LOGIN_REQUIRED:")[-1].strip()[:200]
                    if "LOGIN_REQUIRED:" in final_result_str
                    else "The site asks for an account"
                )
                return ApplyResult(
                    success=False,
                    message=f"login_required:{detail}",
                    adapter_used=self.name,
                )

            if "job_closed" in result_text:
                reason = (
                    final_result_str.split("JOB_CLOSED:")[-1].strip()[:200]
                    if "JOB_CLOSED:" in final_result_str
                    else "Job is no longer available"
                )
                return ApplyResult(
                    success=False,
                    message=f"job_closed:{reason}",
                    adapter_used=self.name,
                )

            return ApplyResult(
                success=False,
                message=unknown_outcome_message(final_result_str, agent_success(result)),
                adapter_used=self.name,
            )
        except asyncio.TimeoutError:
            logger.error("Agent timed out after %ds", settings.agent_timeout_s)
            return ApplyResult(
                success=False,
                message=f"Agent timed out ({settings.agent_timeout_s}s)",
                adapter_used=self.name,
            )
        except ImportError as e:
            # Name the missing piece: a browser-use version change once hid behind "not installed".
            return ApplyResult(
                success=False,
                message=f"agent cannot start (import error): {e}"[:300],
                adapter_used=self.name,
            )
        except Exception as e:
            logger.error("Agent adapter error: %s", e)
            return ApplyResult(success=False, message=f"Agent error: {e}", adapter_used=self.name)
