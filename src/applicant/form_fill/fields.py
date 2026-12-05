"""Reading an application form: every control, its question, its options.

EXTRACT_JS runs in the page (or the iframe holding the form). It reads only the <form> holding
most of the controls when there is one (not a newsletter or search box beside it) and marks it
`data-jf-root`. It tags each control with `data-jf-key` (radio / checkbox group members also get
`data-jf-opt`, their option index) so the filler can find it again, and returns plain rows.
parse_fields() checks those rows: they come from the employer's page and are untrusted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

MAX_FIELDS = 80
MAX_LABEL = 300
MAX_OPTIONS = 60
MAX_OPTION_LEN = 120

KINDS = frozenset(
    {"text", "textarea", "select", "radio", "checkbox", "checkbox_group", "combobox", "file", "buttons"}
)
# Kinds answered with exactly one of the field's options.
SINGLE_CHOICE = frozenset({"select", "radio", "buttons"})
# Kinds whose options are clicked by their index (`data-jf-opt`), not found by their text.
INDEXED_CHOICE = frozenset({"radio", "checkbox_group", "buttons"})
INPUT_TYPES = frozenset({"text", "email", "tel", "url", "number", "date", "month", "search"})
_KEY = re.compile(r"^f\d{1,4}$")


@dataclass(frozen=True)
class FormField:
    key: str
    label: str
    kind: str
    required: bool = False
    options: tuple[str, ...] = ()
    input_type: str = "text"
    # More options than MAX_OPTIONS (countries, universities): answered as text to search for.
    long_list: bool = False

    def as_prompt_row(self) -> dict[str, Any]:
        row: dict[str, Any] = {"key": self.key, "label": self.label, "kind": self.kind}
        if self.kind == "text" and self.input_type != "text":
            row["type"] = self.input_type
        if self.required:
            row["required"] = True
        if self.options:
            row["options"] = list(self.options)
        if self.long_list:
            row["options"] = "too many to list: answer with the option text to search for"
        return row


def _clean(text: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(text)).strip()[:limit] if isinstance(text, str) else ""


def _parse_row(row: Any) -> FormField | None:
    if not isinstance(row, dict):
        return None
    key, kind = row.get("key"), row.get("kind")
    if not isinstance(key, str) or not _KEY.match(key) or kind not in KINDS:
        return None
    raw_options = row.get("options") if isinstance(row.get("options"), list) else []
    cleaned = tuple(_clean(x, MAX_OPTION_LEN) for x in raw_options)
    if kind in INDEXED_CHOICE and not all(cleaned):
        # A blank option dropped here would shift every index after it: skip the question.
        return None
    options = tuple(o for o in cleaned if o)
    long_list = len(options) > MAX_OPTIONS and kind in ("select", "combobox")
    input_type = row.get("input_type") if row.get("input_type") in INPUT_TYPES else "text"
    return FormField(
        key=key,
        label=_clean(row.get("label"), MAX_LABEL),
        kind=kind,
        required=row.get("required") is True,
        options=() if long_list else options[:MAX_OPTIONS],
        input_type=input_type,
        long_list=long_list,
    )


def parse_fields(rows: Any) -> list[FormField]:
    """The usable fields of EXTRACT_JS's output, in page order, at most MAX_FIELDS."""
    fields: list[FormField] = []
    seen: set[str] = set()
    for row in rows if isinstance(rows, list) else []:
        field = _parse_row(row)
        if field and field.key not in seen:
            seen.add(field.key)
            fields.append(field)
        if len(fields) == MAX_FIELDS:
            break
    return fields


EXTRACT_JS = r"""
() => {
  const clean = (t) => (t || '').replace(/\s+/g, ' ').trim();
  const textOf = (el) => clean(el ? (el.innerText || el.textContent) : '');
  const shown = (el) => {
    if (!el) return false;
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const labelFor = (el) => el.id ? document.querySelector('label[for="' + CSS.escape(el.id) + '"]') : null;
  const ownLabel = (el) => {
    const l = labelFor(el) || el.closest('label');
    if (l) return textOf(l);
    const by = el.getAttribute('aria-labelledby');
    if (by) {
      const t = clean(by.split(/\s+/).map((id) => textOf(document.getElementById(id))).join(' '));
      if (t) return t;
    }
    return clean(el.getAttribute('aria-label'));
  };
  const BOX = 'fieldset, [role="radiogroup"], [role="group"], .application-question, .field, ' +
              '[class*="question"], [class*="Question"], [class*="field"], [class*="Field"]';
  const questionOf = (el, exclude) => {
    let box = el.closest(BOX);
    for (let depth = 0; box && depth < 3; depth++) {
      const legend = box.querySelector('legend');
      if (legend && textOf(legend)) return textOf(legend);
      if (box.getAttribute('aria-label')) return clean(box.getAttribute('aria-label'));
      const by = box.getAttribute('aria-labelledby');
      if (by && textOf(document.getElementById(by))) return textOf(document.getElementById(by));
      for (const c of box.querySelectorAll('label, [class*="label"], [class*="Label"], [class*="title"], p, span, div')) {
        const t = textOf(c);
        if (t && t.length < 400 && !exclude.has(t) && !c.querySelector('input, select, textarea')) return t;
      }
      box = box.parentElement ? box.parentElement.closest(BOX) : null;
    }
    return '';
  };
  const isRequired = (el, label) =>
    el.required || el.getAttribute('aria-required') === 'true' || /[*✱]/.test(label) || /\(required\)/i.test(label);
  const stripStar = (label) => clean(label.replace(/[✱*]/g, ' ').replace(/\(required\)/i, ''));
  // Upload buttons label their hidden file input with a verb; the question sits above.
  const GENERIC = /^(attach|upload( file)?|browse|choose( a)? file|select( a)? file|drop files? here)$/i;

  // Checkboxes without a shared name that form one question (Ashby): the nearest ancestor,
  // up to 3 levels, holding several visible checkboxes and no other kind of control.
  const choiceShown = (c) => shown(c) || shown(labelFor(c) || c.closest('label'));
  const checkboxBox = (el) => {
    let a = el.parentElement;
    for (let i = 0; a && i < 4; i++, a = a.parentElement) {
      if (a.querySelector('input:not([type=checkbox]):not([type=hidden]), textarea, select')) return null;
      if (Array.from(a.querySelectorAll('input[type=checkbox]')).filter(choiceShown).length > 1) return a;
    }
    return null;
  };
  const boxGroups = new Set();

  document.querySelectorAll('[data-jf-key], [data-jf-root]').forEach((el) => {
    el.removeAttribute('data-jf-key');
    el.removeAttribute('data-jf-opt');
    el.removeAttribute('data-jf-root');
  });
  const usable = (el) => {
    const type = (el.getAttribute('type') || el.tagName).toLowerCase();
    const choice = type === 'radio' || type === 'checkbox';
    const visible = shown(el) || (choice && shown(labelFor(el) || el.closest('label')));
    if (type !== 'file' && !visible) return false;
    if (el.disabled || (el.readOnly && type !== 'file')) return false;
    // React's hidden validation twins of custom dropdowns, and captcha response fields.
    if (type !== 'file' && el.getAttribute('aria-hidden') === 'true') return false;
    return !(/captcha/i.test(el.name || '') || /captcha/i.test(el.id || ''));
  };
  const everything = Array.from(document.querySelectorAll(
    'input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=image]):not([type=reset])' +
    ':not([type=password]), textarea, select'));
  // The application is the <form> holding most usable controls, when it holds at least half of
  // them; otherwise (forms built from divs) the whole page.
  const perForm = new Map();
  const usableAll = everything.filter(usable);
  for (const el of usableAll) {
    const f = el.closest('form');
    if (f) perForm.set(f, (perForm.get(f) || 0) + 1);
  }
  let root = document;
  let best = 0;
  for (const [f, count] of perForm) if (count > best) { root = f; best = count; }
  if (root !== document && best * 2 < usableAll.length) root = document;
  if (root !== document) root.setAttribute('data-jf-root', '1');
  const inRoot = (el) => root === document || root.contains(el);
  const controls = everything.filter(inRoot);
  const rows = [];
  const groups = new Map();
  let n = 0;
  const nextKey = () => 'f' + (++n);
  // Options are numbered after unlabelled members are dropped, so option i is data-jf-opt i.
  const labelled = (members) => members.filter((c) => ownLabel(c));

  for (const el of controls) {
    const type = (el.getAttribute('type') || el.tagName).toLowerCase();
    const choice = type === 'radio' || type === 'checkbox';
    if (!usable(el)) continue;

    if (choice) {
      const name = el.name || '';
      const same = name ? controls.filter((c) => c.name === name && c.type === el.type) : [el];
      const box = type === 'checkbox' && same.length === 1 ? checkboxBox(el) : null;
      if (box) {
        if (boxGroups.has(box)) continue;
        boxGroups.add(box);
        const members = labelled(Array.from(box.querySelectorAll('input[type=checkbox]')).filter(choiceShown));
        if (members.length < 2) continue;
        const options = members.map(ownLabel);
        const label = questionOf(box, new Set(options));
        const key = nextKey();
        members.forEach((c, i) => { c.setAttribute('data-jf-key', key); c.setAttribute('data-jf-opt', String(i)); });
        rows.push({key, label: stripStar(label), kind: 'checkbox_group',
                   required: members.some((c) => isRequired(c, label)), options});
        continue;
      }
      if (type === 'checkbox' && same.length === 1) {
        const label = ownLabel(el) || questionOf(el, new Set());
        el.setAttribute('data-jf-key', nextKey());
        rows.push({key: 'f' + n, label: stripStar(label), kind: 'checkbox', required: isRequired(el, label), options: []});
        continue;
      }
      const gid = type + ':' + (name || ('anon' + n));
      if (groups.has(gid)) continue;
      groups.set(gid, null);
      const members = labelled(same);
      if (!members.length) continue;
      const options = members.map(ownLabel);
      const label = questionOf(el, new Set(options)) || name;
      const key = nextKey();
      members.forEach((c, i) => { c.setAttribute('data-jf-key', key); c.setAttribute('data-jf-opt', String(i)); });
      rows.push({key, label: stripStar(label), kind: type === 'radio' ? 'radio' : 'checkbox_group',
                 required: members.some((c) => isRequired(c, label)), options});
      continue;
    }

    let label = ownLabel(el);
    if (!label || GENERIC.test(label)) label = questionOf(el, new Set([label])) || label;
    label = label || clean(el.placeholder) || clean(el.name);
    const key = nextKey();
    el.setAttribute('data-jf-key', key);
    const row = {key, label: stripStar(label), required: isRequired(el, label), options: []};
    if (el.tagName === 'SELECT') {
      row.kind = 'select';
      row.options = Array.from(el.options).filter((o, i) => clean(o.text) && !(i === 0 && !o.value)).map((o) => clean(o.text));
    } else if (el.tagName === 'TEXTAREA') {
      row.kind = 'textarea';
    } else if (type === 'file') {
      row.kind = 'file';
    } else if (el.getAttribute('role') === 'combobox' || el.getAttribute('aria-autocomplete') === 'list') {
      row.kind = 'combobox';
    } else {
      row.kind = 'text';
      row.input_type = type;
    }
    rows.push(row);
  }

  // Toggle buttons used as a choice (Ashby's Yes / No): a parent holding 2-6 aria-pressed buttons.
  const parents = new Set(Array.from(root.querySelectorAll('button[aria-pressed]')).map((b) => b.parentElement));
  for (const parent of parents) {
    const buttons = Array.from(parent.querySelectorAll(':scope > button[aria-pressed]')).filter(shown);
    if (buttons.length < 2 || buttons.length > 6) continue;
    const options = buttons.map(textOf);
    if (options.some((o) => !o || o.length > 40)) continue;
    const label = questionOf(parent, new Set(options));
    const key = nextKey();
    buttons.forEach((b, i) => { b.setAttribute('data-jf-key', key); b.setAttribute('data-jf-opt', String(i)); });
    rows.push({key, label: stripStar(label), kind: 'buttons', required: /[*✱]/.test(label), options});
  }
  return rows;
}
"""

# Which required fields are still empty (or lost their tag), by key (comboboxes are checked by the
# site on submit).
MISSING_REQUIRED_JS = r"""
(keys) => {
  const missing = [];
  for (const key of keys) {
    const els = Array.from(document.querySelectorAll('[data-jf-key="' + key + '"]'));
    // The page redrew the control and our tag went with it: we cannot tell it was filled.
    if (!els.length) { missing.push(key); continue; }
    const el = els[0];
    const type = (el.getAttribute('type') || el.tagName).toLowerCase();
    let ok;
    if (el.tagName === 'BUTTON') ok = els.some((e) => e.getAttribute('aria-pressed') === 'true');
    else if (type === 'radio' || type === 'checkbox') ok = els.some((e) => e.checked);
    else if (type === 'file') ok = el.files && el.files.length > 0;
    else ok = (el.value || '').trim() !== '';
    if (!ok) missing.push(key);
  }
  return missing;
}
"""
