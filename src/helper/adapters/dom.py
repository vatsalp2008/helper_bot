"""Reading and filling application forms from the page itself (Lever, Ashby; later the generic adapter).

Neither Lever nor Ashby publishes its form questions, so helper scans the rendered form. Every question block becomes
a FormQuestion whose field_name is a stable key (the block's question id or field name). The scan also tags each block
with data-helper-key, so filling finds it again in the live page.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Optional

from ..models import FormQuestion
from .common import FieldResult, error_text, keyboard, tick

# Returns one entry per question block: {key, label, type, required, options, description}.
DISCOVER_JS = r"""
() => {
  const out = [];
  const text = el => el ? (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim() : '';
  const clean = s => s.replace(/\s*[✱*]+\s*$/, '').replace(/^\s*[✱*]+\s*/, '').trim();
  const placeholder = s => /^select\b|^choose\b|^-+$|^$/i.test(s.trim());
  const optionLabel = input => {
    if (input.labels && input.labels.length) return text(input.labels[0]);
    const wrap = input.closest('label');
    if (wrap) return text(wrap);
    const option = input.closest('[role=radio], [role=checkbox]');  // Rippling (2026-12-08)
    const ids = option && option !== input ? (option.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean) : [];
    return ids.map(id => text(document.getElementById(id))).join(' ').trim() || (input.value || '');
  };
  const push = (c, key, label, type, required, options, description) => {
    if (!label || out.some(o => o.key === key)) return;
    c.setAttribute('data-helper-key', key);
    out.push({key, label: clean(label), type, required: !!required, options: options.filter(o => o && !placeholder(o)),
              description: description || null});
  };

  // Ashby: every question sits in an element carrying its id (data-field-path); radio and checkbox groups put
  // a fieldset inside it, other fields are the element itself.
  for (const c of document.querySelectorAll('[data-field-path]')) {
    const title = c.querySelector('.ashby-application-form-question-title');
    if (!title || c.parentElement.closest('[data-field-path]')) continue;
    // Education History is a set of entries, one per school (ashby.fill_education); read as one checkbox, it came
    // to Claude as a question nobody could answer (Secureframe, 2026-11-21)
    if (c.getAttribute('data-field-path') === '_systemfield_education_history') continue;
    const key = 'ashby:' + (c.getAttribute('data-field-path') || clean(text(title)));
    const required = /_required/.test(title.className) || !!c.querySelector('[required],[aria-required=true]');
    const description = text(c.querySelector('.ashby-application-form-question-description'));
    let type = null, options = [];
    // a phone box with a consent choice under the same title ("Phone Number" with "Yes - I consent to receiving text
    // messages", Illumio, 2026-11-23): read as the radio alone, the required number stayed empty and nothing was sent.
    // Two questions: the box, keyed on its own wrapper, and the choice, keyed on the field.
    const box = c.querySelector('input[type=tel], input[type=text], input[type=email], input:not([type])');
    if (box && c.querySelector('input[type=radio]') && !c.querySelector('.ashby-application-form-input-yesno')) {
      let wrap = box;
      while (wrap.parentElement && wrap.parentElement !== c && !wrap.parentElement.querySelector('input[type=radio]'))
        wrap = wrap.parentElement;
      // with no wrapper of its own (the box beside the choices, or right in the field: Illumio's live form, where the
      // field's own key replaced the box's), the box itself carries the key; _inside reads a tagged control
      push(wrap, key + ':box', text(title), 'text', required, [], null);
      const choices = [...c.querySelectorAll('input[type=radio]')].map(optionLabel);
      const sms = choices.some(o => /text messag|\bsms\b/i.test(o || ''));
      push(c, key, sms ? 'Consent to receive text messages (' + clean(text(title)) + ')' : text(title), 'radio',
           required, choices, description);
      continue;
    }
    if (c.querySelector('.ashby-application-form-input-yesno')) { type = 'yesno'; options = ['Yes', 'No']; }
    else if (c.querySelector('input[type=radio]')) {
      type = 'radio';
      options = [...c.querySelectorAll('input[type=radio]')].map(optionLabel);
    } else if (c.querySelector('.ashby-application-form-input-checkbox-group')) {
      type = 'multi_select';
      options = [...c.querySelectorAll('input[type=checkbox]')].map(optionLabel);
    } else if (c.querySelector('input[type=checkbox]')) { type = 'boolean'; options = [clean(text(title))]; }
    else if (c.querySelector('input[type=file]')) type = 'file';
    else if (c.querySelector('textarea')) type = 'textarea';
    else if (c.querySelector('.ashby-application-form-input-date')) type = 'date';
    else if (c.querySelector('[role=combobox], .ashby-application-form-input-autocomplete')) type = 'combobox';
    else if (c.querySelector('select')) { type = 'select'; options = [...c.querySelector('select').options].map(o => o.text); }
    else if (c.querySelector('input')) type = 'text';
    if (type) push(c, key, text(title), type, required, options, description);
  }

  // Lever: one .application-question per question (li in the form, div in the EEO survey), keyed by the control's name.
  for (const c of document.querySelectorAll('.application-question')) {
    const labelEl = c.querySelector('.application-label .text') || c.querySelector('.application-label');
    const control = c.querySelector('input:not([type=hidden]), select, textarea');
    if (!labelEl || !control) continue;
    const label = text(labelEl).split(' ✱')[0];
    const required = !!c.querySelector('.required') || control.required;
    const key = 'lever:' + (control.name || clean(label));
    let type, options = [];
    if (control.type === 'file') type = 'file';
    else if (control.tagName === 'SELECT') { type = 'select'; options = [...control.options].map(o => o.text); }
    else if (control.type === 'radio') { type = 'radio'; options = [...c.querySelectorAll('input[type=radio]')].map(optionLabel); }
    else if (control.type === 'checkbox') {
      const boxes = [...c.querySelectorAll('input[type=checkbox]')];
      if (boxes.length > 1) { type = 'multi_select'; options = boxes.map(optionLabel); }
      else { type = 'boolean'; options = [optionLabel(control)]; }
    } else if (control.tagName === 'TEXTAREA') type = 'textarea';
    else if (control.id === 'location-input' || control.name === 'location') type = 'combobox';
    else type = 'text';
    push(c, key, label, type, required, options, null);
  }
  return out;
}
"""

_ANSWER_INPUTS = "input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=file]):not([type=submit])"


def discover(root: Any) -> list[FormQuestion]:
    """Every question block in the form (a Page or Frame), as FormQuestions keyed for filling."""
    found = root.evaluate(DISCOVER_JS)
    questions = []
    for f in found:
        if f["type"] == "combobox" and not f["options"] and not f["key"].endswith("_systemfield_location"):
            # an Ashby search box keeps its choices behind the arrow beside it: read them, so the answer is one of
            # them (Ashby's own Location is a place search, which lists nothing until typed into)
            f["options"] = autocomplete_options(root, f["key"])
        section = "eeoc" if re.search(r"(?i)^(gender|race|ethnicity|veteran|disability|hispanic)", f["label"]) else "questions"
        questions.append(FormQuestion(label=f["label"], field_name=f["key"], type=f["type"], required=f["required"],
                                      options=f["options"], description=f.get("description"), section=section))
    return questions


def _block(root: Any, key: str) -> Any:
    return root.locator(f"[data-helper-key={json.dumps(key, ensure_ascii=False)}]")


def _labels(block: Any, kind: str) -> list[tuple[Any, str]]:
    inputs = block.locator(f"input[type={kind}]")
    out = []
    for i in range(inputs.count()):
        el = inputs.nth(i)
        # Rippling names each hidden radio through its role=radio option's aria-labelledby (2026-12-08)
        label = el.evaluate("i => { const o = i.closest('[role=radio],[role=checkbox]'); const ids = o && o !== i ? "
                            "(o.getAttribute('aria-labelledby') || '').split(/\\s+/).filter(Boolean) : []; "
                            "const named = ids.map(id => (document.getElementById(id) || {}).innerText || '').join(' '); "
                            "return (i.labels && i.labels.length ? i.labels[0].innerText : (i.closest('label') ? "
                            "i.closest('label').innerText : named.trim() || i.value || '')).replace(/\\s+/g, ' ').trim(); }")
        out.append((el, label))
    return out


def _pick(wanted: str, options: list[str]) -> Optional[int]:
    from ..answers import match_option

    best, score = match_option(wanted, options)
    return options.index(best) if best is not None and score >= 0.8 else None


# a unit at the end of a street: "Apt B406", "Unit 3", "Suite 200", "#12" (Address Line 2 takes it)
_UNIT_RE = re.compile(r"(?i)[,\s]+(?:apt|apartment|unit|suite|ste|#)\.?\s*#?\s*[\w-]+\s*$")


def _flat(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split())


_AUTOCOMPLETE = ".ashby-application-form-input-autocomplete"


def _whole_list_button(field: Any) -> Any:
    """The arrow button beside an Ashby search box: it opens every choice, where typing shows only the matches."""
    return field.locator("xpath=following-sibling::button[1]")


def _open_whole_list(root: Any, field: Any, timeout_ms: int) -> tuple[Any, list[str]]:
    """Open an Ashby search box's whole list with its arrow and read the choices ([] when no list opens)."""
    items = root.locator(_OPTIONS)
    button = _whole_list_button(field)
    if not button.count():
        return items, []
    button.click(timeout=5000)
    try:
        items.first.wait_for(state="visible", timeout=timeout_ms)
    except Exception:
        return items, []
    return items, [" ".join(t.split()) for t in items.all_inner_texts()]


def autocomplete_options(root: Any, key: str, timeout_ms: int = 2500) -> list[str]:
    """Every choice of an Ashby search box ("Start typing..." with an arrow beside it), read by opening its whole list
    and closing it again; nothing is picked. Shield AI's "How did you hear about us?" (2026-12-06) shows nothing when
    clicked, and the profile's "Career site" matched none of its choices, so the answer was planned blind and the
    typed text, which Ashby drops, counted as filled. [] for any other box, or when no list opens."""
    field = _block(root, key).locator(_AUTOCOMPLETE).first
    texts: list[str] = []
    try:
        if field.count():
            _, texts = _open_whole_list(root, field, timeout_ms)
    except Exception:
        texts = []
    finally:
        if texts:
            try:
                keyboard(root).press("Escape")
            except Exception:
                pass
    return [t for t in dict.fromkeys(texts) if t]


def _choose_from_whole_list(root: Any, field: Any, wanted: str, timeout_ms: int = 3000) -> tuple[bool, str]:
    """Pick `wanted` from an Ashby search box's whole list when typing it showed nothing. Typed text never counts
    there: Shield AI's form showed "Career site" in the box, helper counted it filled, and the submit came back
    "Missing entry for required field: How did you hear about us?" (2026-12-06)."""
    field.fill("")  # the search words would narrow the list
    items, texts = _open_whole_list(root, field, timeout_ms)
    index = _pick(wanted, texts) if texts else None
    if index is None:
        keyboard(root).press("Escape")
        if not texts:
            return False, f"no suggestion showed for '{wanted}', and this box keeps only a picked suggestion"
        return False, f"no option matches '{wanted}' (choices: {', '.join(texts[:10])})"
    items.nth(index).click()
    return True, texts[index]


def _choose_suggestion(root: Any, field: Any, typed: str, wanted: str, timeout_ms: int = 6000,
                       must_have: Optional[str] = None, whole_list: bool = False) -> tuple[bool, str]:
    """Type into an autocomplete box and click the suggestion that best matches `wanted`. With `must_have` (his city
    and ZIP: an address list holds the same street in every state, Vatsal, 2026-12-02), only a suggestion in his city
    counts, the one with his ZIP first when the list shows ZIPs, and none of them means nothing is picked. With
    `whole_list`, an Ashby search box that lists nothing for the typed words gets `wanted` picked from its whole list,
    or counts as not filled; other boxes keep the typed words (a place search with no suggestions)."""
    field.click()
    field.fill("")
    field.type(typed, delay=50)
    options = root.locator("[role=option]:visible, .dropdown-results .dropdown-location:visible")
    try:
        options.first.wait_for(state="visible", timeout=timeout_ms)
    except Exception:
        if must_have:
            return False, f"no suggestion showed for '{typed}'"
        if whole_list and field.evaluate("(e, c) => e.matches(c)", _AUTOCOMPLETE):
            return _choose_from_whole_list(root, field, wanted)
        return True, typed
    texts = [t.strip() for t in options.all_inner_texts()]
    pool = list(range(len(texts)))
    if must_have:
        need = _flat(must_have).split()
        place = [w for w in need if not w.isdigit()]  # the city: required
        zips = [w for w in need if w.isdigit()]  # the ZIP: preferred, as a list may show none ("Seattle, WA, USA")
        words = _flat(typed).split()[:2]  # and this street: its house number and name
        pool = [i for i in pool if all(w in _flat(texts[i]).split() for w in place + words)]
        with_zip = [i for i in pool if all(w in _flat(texts[i]).split() for w in zips)]
        pool = with_zip or pool
        if not pool:
            keyboard(root).press("Escape")
            return False, f"no suggestion in {must_have} (saw: {', '.join(texts[:6])})"
    shown = [texts[i] for i in pool]
    index = _pick(wanted, shown)
    if index is None:
        index = next((i for i, t in enumerate(shown) if _flat(t).startswith(_flat(typed))), None)
    if index is None and must_have:
        index = 0  # the street, in his city and ZIP
    if index is None:
        keyboard(root).press("Escape")
        return False, f"no suggestion matches '{wanted}' (saw: {', '.join(texts[:6])})"
    options.nth(pool[index]).click()
    return True, shown[index]


def _choose_degree_suggestion(root: Any, field: Any, degree: str, timeout_ms: int = 6000) -> tuple[bool, str]:
    """A degree list behind a search box: "Master of Science" listed nothing on Snowflake's Ashby form, the typed text
    stayed, and the form refused the submit with "Missing entry for required field: DEGREE" (2026-12-01). Search the
    degree, then its level ("Master"), and pick the entry Workday's degree matcher accepts; typed text never counts."""
    from .workday_page import degree_score

    seen: list[str] = []
    for term in dict.fromkeys([degree, degree.split()[0] if degree.split() else degree]):
        field.click()
        field.fill("")
        field.type(term, delay=50)
        options = root.locator("[role=option]:visible")
        try:
            options.first.wait_for(state="visible", timeout=timeout_ms)
        except Exception:
            continue
        texts = [" ".join(t.split()) for t in options.all_inner_texts()]
        seen = texts or seen
        scored = sorted(((degree_score(degree, t), -len(t), i) for i, t in enumerate(texts) if t), reverse=True)
        if scored and scored[0][0] >= 0.85:
            options.nth(scored[0][2]).click()
            return True, texts[scored[0][2]]
    field.fill("")
    keyboard(root).press("Escape")
    shown = f"saw: {', '.join(seen[:6])}" if seen else "the search listed nothing"
    return False, f"no degree in the list matches '{degree}' ({shown})"


_MENU_TOGGLE = "button[aria-haspopup]"


def _choose_from_menu(root: Any, block: Any, wanted: str) -> tuple[bool, Optional[str], str]:
    """A styled dropdown whose real <select> stays empty until something is picked: BambooHR's Fabric select keeps
    its choices in a pop-up menu (All Options' State and Country, 2026-11-18). Open it and click the best item."""
    from ..answers import us_state_name

    toggle = block.locator(_MENU_TOGGLE).first
    toggle.click()
    menu = toggle.get_attribute("data-menu-id") or toggle.get_attribute("aria-controls")
    items = (root.locator(f"[id={json.dumps(menu, ensure_ascii=False)}] [role=menuitem], [id={json.dumps(menu, ensure_ascii=False)}] [role=option]") if menu
             else root.locator("[role=menuitem]:visible, [role=option]:visible"))
    try:
        items.first.wait_for(state="visible", timeout=5000)
    except Exception:
        keyboard(root).press("Escape")
        return False, wanted, "the dropdown's list didn't open"
    texts = [" ".join(t.split()) for t in items.all_inner_texts()]
    index = _pick(wanted, texts)
    if index is None and us_state_name(wanted):  # "WA" in a list of full names
        index = _pick(us_state_name(wanted) or "", texts)
    if index is None:
        keyboard(root).press("Escape")
        return False, wanted, f"no option matches '{wanted}' (choices: {', '.join(texts[:10])})"
    items.nth(index).click()
    return True, texts[index], ""


_COMBOBOX = "[role=combobox]"
# a dropdown's choices: options, or the cells of the grid Oracle's cx-select opens (Vertiv, 2026-11-19)
_OPTIONS = "[role=option]:visible, [role=gridcell]:visible"
# a multi-select's box keeps its hidden input empty and shows the picks in its own label: PrimeVue's MultiSelect
# (Disney's "Which of these potential reasons...", 2026-12-18 and 2026-12-22: "still shows nothing after picking")
_SHOWN_JS = r"""e => {
  const own = (e.value !== undefined ? e.value : e.innerText || '').replace(/\s+/g, ' ').trim();
  const multi = own ? null : e.closest('[data-pc-name=multiselect], .p-multiselect');
  const label = multi && multi.querySelector('.p-multiselect-label');
  if (label && !label.matches('.p-placeholder, .p-multiselect-label-empty'))
    return (label.innerText || '').replace(/\s+/g, ' ').trim();
  return own;
}"""
_MULTI_JS = ("e => !!e.closest('[data-pc-name=multiselect], .p-multiselect') || "
             "(document.getElementById(e.getAttribute('aria-controls') || '') || {getAttribute: () => null})"
             ".getAttribute('aria-multiselectable') === 'true'")
_UNPICKED = re.compile(r"(?i)^(select|choose|search|pick)\b.{0,15}$|^$")


def _click(el: Any, timeout_ms: int = 4000) -> None:
    """Click a dropdown or one of its options. When something lies over it (the "Olivia" chat assistant and its
    backdrop over Eightfold's form: every dropdown's click timed out, Boston Scientific, 2026-12-08), the click goes
    to the element itself instead, and a box that still won't open gets the keyboard's arrow."""
    try:
        el.click(timeout=timeout_ms)
        return
    except Exception as exc:
        blocked = exc
    try:
        role = el.get_attribute("role", timeout=2000)  # an option is gone once picked: ask before the click
        el.scroll_into_view_if_needed(timeout=2000)
        el.dispatch_event("click", timeout=2000)
    except Exception:
        raise blocked
    if role == "combobox":
        try:
            if el.get_attribute("aria-expanded", timeout=2000) == "false":
                el.focus(timeout=2000)
                el.press("ArrowDown", timeout=2000)
        except Exception:
            pass


def _open_options(root: Any, combo: Any, timeout_ms: int) -> tuple[Any, list[str]]:
    """Click an ARIA combobox and read the options its list shows ([] when none show)."""
    _click(combo)
    ref = combo.get_attribute("aria-controls") or combo.get_attribute("aria-owns")
    items = root.locator(_OPTIONS)
    if ref:
        # the list this box opened, when it names it: never another one still showing. Eightfold's lists linger a
        # moment after Escape, and every dropdown after the first Yes/No question read "Yes, No" (Boston
        # Scientific, 2026-12-08)
        own = root.locator(f"[id={json.dumps(ref, ensure_ascii=False)}] [role=option]:visible, [id={json.dumps(ref, ensure_ascii=False)}] [role=gridcell]:visible")
        try:
            own.first.wait_for(state="visible", timeout=timeout_ms)
            items = own
        except Exception:
            if root.locator(f"[id={json.dumps(ref, ensure_ascii=False)}]").count():
                return own, []  # its own list is there but shows nothing yet (a search that wants typing)
    try:
        items.first.wait_for(state="visible", timeout=timeout_ms)
    except Exception:
        return items, []
    return items, [" ".join(t.split()) for t in items.all_inner_texts()]


def _close_list(root: Any, combo: Any) -> None:
    """Close a dropdown's list: Escape, then a second click on the box when it still says it's open (Eightfold's list
    stayed over the next question and its click opened nothing, 2026-12-08)."""
    try:
        keyboard(root).press("Escape")
    except Exception:
        pass
    try:
        if combo.get_attribute("aria-expanded") == "true":
            combo.click(timeout=2000)
    except Exception:
        pass


def listbox_options(root: Any, key: str, timeout_ms: int = 2500) -> list[str]:
    """The choices of an ARIA dropdown (Rippling, 2026-11-18), read by opening its list and closing it again; nothing
    is picked. [] for a box that shows nothing until typed into (a place search)."""
    combo = _inside(_block(root, key), _COMBOBOX)
    texts: list[str] = []
    if not combo.count():
        return texts
    # a list that names its box opens once more if the first click found nothing (Eightfold's Veteran Status, read
    # while the last list was still closing, 2026-12-08)
    for attempt in range(2 if combo.get_attribute("aria-controls") else 1):
        try:
            _, texts = _open_options(root, combo, timeout_ms)
        except Exception:
            texts = []
        finally:
            _close_list(root, combo)
        if texts:
            break
        if attempt == 0:
            try:
                combo.page.wait_for_timeout(700)
            except Exception:
                pass
    return [t for t in dict.fromkeys(texts) if t]


def _choose_from_listbox(root: Any, combo: Any, wanted: str) -> tuple[bool, Optional[str], str]:
    """An ARIA dropdown (Rippling's role=combobox, 2026-11-18): open its list and click the best option. A dropdown
    with a search box gets the answer's first words typed when the option isn't in view (long lists)."""
    from ..answers import us_state_name

    def best(texts: list[str]) -> Optional[int]:
        index = _pick(wanted, texts) if texts else None
        if index is None and texts and us_state_name(wanted):  # "WA" in a list of full names
            index = _pick(us_state_name(wanted) or "", texts)
        return index

    items, texts = _open_options(root, combo, 5000)
    index = best(texts)
    if index is None and combo.evaluate("e => e.tagName === 'INPUT'"):
        before = texts
        combo.fill("")
        combo.type(re.split(r"[(,]", wanted)[0].strip()[:30], delay=40)
        # the list redraws a moment after typing, and until then it still shows its first options: Oracle's Postal
        # Code, City and County searches read "00501, Holtsville, Suffolk, NY..." and stayed empty (INL, Coherent,
        # 2026-12-22). Its own list is read again until the answer shows, or it has changed and settled.
        ref = combo.get_attribute("aria-controls") or combo.get_attribute("aria-owns")
        own = f"[id={json.dumps(ref, ensure_ascii=False)}]" if ref else ""
        items = root.locator(f"{own} [role=option]:visible, {own} [role=gridcell]:visible"
                             if own and root.locator(own).count() else _OPTIONS)
        texts, last, steady, deadline = [], None, 0, time.time() + 5
        while True:
            try:
                current = [" ".join(t.split()) for t in items.all_inner_texts()]
            except Exception:
                current = []
            if current and best(current) is not None:
                texts = current
                break
            steady = steady + 1 if current and current == last and current != before else 0
            last = current
            if steady >= 3 or time.time() > deadline:
                texts = current
                break
            time.sleep(0.25)
        index = best(texts)
        if index is None and len(wanted) >= 6:
            # an address search lists whole addresses: "<street>, <city>, <state> <ZIP>, United States" for the street
            # typed (WM's Address Line 1, 2026-12-01: the typed street alone doesn't count until a suggestion is picked)
            flat = lambda t: " ".join(re.sub(r"[^a-z0-9]+", " ", t.lower()).split())  # noqa: E731
            index = next((i for i, t in enumerate(texts) if flat(t).startswith(flat(wanted))), None)
    if index is None:
        keyboard(root).press("Escape")
        if not texts:
            return False, wanted, "the dropdown's list didn't open"
        return False, wanted, f"no option matches '{wanted}' (choices: {', '.join(texts[:10])})"
    label = texts[index]

    def picked() -> tuple[bool, str]:
        shown = ""
        for _ in range(10):  # the box shows the pick a moment later
            shown = combo.evaluate(_SHOWN_JS)
            if not _UNPICKED.match(shown):
                return True, shown
            time.sleep(0.2)
        return False, shown

    try:
        _click(items.nth(index))
        ok, shown = picked()
    except Exception:
        ok, shown = False, ""
    if not ok and combo.evaluate("e => e.tagName === 'INPUT' && !e.readOnly"):
        # a long list redraws as it scrolls, so a pick far down missed or its option was gone (Eightfold's states and
        # veteran choices, Boston Scientific, 2026-12-08): the pick's own words typed narrow the list, then pick again
        try:
            _close_list(root, combo)
            _click(combo)
            combo.fill("")
            combo.type(label[:30], delay=30)
            ref = combo.get_attribute("aria-controls")
            narrowed = root.locator(f"[id={json.dumps(ref, ensure_ascii=False)}] [role=option]:visible" if ref else _OPTIONS)
            narrowed.first.wait_for(state="visible", timeout=4000)
            again = _pick(label, [" ".join(t.split()) for t in narrowed.all_inner_texts()])
            if again is not None:
                _click(narrowed.nth(again))
                ok, shown = picked()
        except Exception:
            pass
    if not ok:
        return False, label, f"the dropdown still shows '{shown or 'nothing'}' after picking '{label}'"
    try:
        if combo.evaluate(_MULTI_JS):  # a multi-select's list stays open after a pick and covers what's below it
            _close_list(root, combo)
    except Exception:
        pass
    return True, label, ""


def _choose_aria_radio(block: Any, wanted: str) -> tuple[bool, Optional[str], str]:
    """A radio group of role=radio elements with no input inside (Rippling's Strong No / No / Yes / Strong Yes
    questions, 2026-11-18): click the best option and check that it took."""
    radios = block.locator("[role=radio]")
    labels = [(radios.nth(i).get_attribute("aria-label") or radios.nth(i).inner_text()).strip()
              for i in range(radios.count())]
    index = _pick(wanted, labels)
    if index is None:
        return False, wanted, f"no option matches '{wanted}' (choices: {', '.join(labels[:8])})"
    radio = radios.nth(index)
    for _ in range(2):
        radio.click()
        for _ in range(10):
            if radio.get_attribute("aria-checked") == "true":
                return True, labels[index], ""
            time.sleep(0.15)
    return False, labels[index], f"the site didn't keep the pick on '{labels[index]}'"


def _choose_pills(block: Any, wanted: list[str]) -> tuple[bool, Optional[str], str]:
    """Oracle's multi-select pills (buttons in a ul role=list; "Check all of the following statements that apply to
    you:", Honeywell, 2026-11-20): click each wanted pill once and check Oracle marks it selected."""
    pills = block.locator("button.cx-select-pill-section")
    labels = [" ".join(pills.nth(i).inner_text().split()) for i in range(pills.count())]
    chosen = []
    for want in wanted:
        index = _pick(want, labels)
        if index is None:
            return False, want, f"no option matches '{want}' (choices: {', '.join(labels[:8])})"
        pill = pills.nth(index)
        if "cx-select-pill-section--selected" not in (pill.get_attribute("class") or ""):
            pill.click()
            for _ in range(10):
                if "cx-select-pill-section--selected" in (pill.get_attribute("class") or ""):
                    break
                time.sleep(0.15)
            else:
                return False, labels[index], f"the site didn't keep the pick on '{labels[index]}'"
        chosen.append(labels[index])
    return True, "; ".join(chosen), ""


def fill_dom_form(root: Any, answers: list[Any], resume_pdf: Path, *, city: Optional[str],
                  pause: Callable[[], None], date_text: Callable[[str], str] = lambda v: v) -> list[FieldResult]:
    """Fill every planned answer whose block is in the form. Never touches the submit button."""
    root.evaluate(DISCOVER_JS)  # tag the blocks in this page load
    results: list[FieldResult] = []
    for a in answers:
        if a.kind in ("skip", "unknown") or (a.value is None and a.type != "file"):
            continue
        block = _block(root, a.field)
        if not block.count():
            results.append(FieldResult(a.field, a.label, not a.required, None,
                                       "not shown on this form" if not a.required else "field not found on the page"))
            continue
        try:
            ok, shown, detail = _fill_one(root, block, a, resume_pdf, city, date_text)
        except Exception as exc:  # a field that won't take input is reported, not fatal
            ok, shown, detail = False, a.value, error_text(exc)
        results.append(FieldResult(a.field, a.label, ok, shown, detail))
        pause()
    return results


# Avature's "From Device" (University of Phoenix, 2026-12-17): the file box is hidden, and the file chosen through the
# button's own file chooser is what uploads the resume and sends the step; setting the hidden box alone did nothing
_CHOOSER_TRIGGERS = "[data-registermethod=file], .uploadResumeTriggerFile"


def _choose_through_trigger(root: Any, box: Any, upload: Path) -> bool:
    """Upload through a button that opens the file chooser, for a hidden file box whose page sends the step itself.
    True when the file went through the chooser (the page has moved on, or finished loading in 30 seconds)."""
    try:
        if not box.count() or box.is_visible():
            return False
        trigger = root.locator(_CHOOSER_TRIGGERS).locator("visible=true").first
        if not trigger.count():
            return False
        page = box.page
        before = page.url
        with page.expect_file_chooser(timeout=10000) as chooser:
            trigger.click(timeout=5000)
        chooser.value.set_files(str(upload))
    except Exception:
        return False
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:  # the step goes on by itself: a new page, or the box gone from this one
        try:
            if page.url != before or not box.count():
                break
        except Exception:
            break
        page.wait_for_timeout(500)
    try:
        page.wait_for_load_state("domcontentloaded", timeout=15000)
    except Exception:
        pass
    return True


def _inside(block: Any, css: str) -> Any:
    """The control in a question's block, or the block itself when the reader tagged the control directly (fields with
    no wrapper of their own)."""
    try:
        if block.evaluate("(e, css) => e.matches(css)", css):
            return block
    except Exception:
        pass
    return block.locator(css).first


UPLOAD_WAIT_MS = 12000


def wait_for_upload(root: Any, name: str, timeout_ms: int = UPLOAD_WAIT_MS) -> bool:
    """Wait until the page shows an uploaded file's name, so the form has the file before helper moves on: Jobvite
    uploads and parses the resume in the background, and Next clicked meanwhile answered "The above information is
    required" though the resume showed up a moment later (McKinstry, 2026-12-04). A form that never shows the name
    costs this wait once per file."""
    try:
        root.get_by_text(name, exact=False).first.wait_for(state="visible", timeout=timeout_ms)
        return True
    except Exception:
        return False


def _holds_file(box: Any) -> bool:
    try:
        return bool(box.evaluate("e => !!(e.files && e.files.length)"))
    except Exception:
        return True  # can't tell: the earlier behavior (count it as taken) stands


UPLOAD_FINISH_MS = 60000
# Ashby shows the file's name at once, beside a spinner (svg.loadingSvg) and a greyed-out Replace button, until the file
# is up: Submit clicked meanwhile sent nothing, and the form sat there unsent (CodeRabbit and Austin Sensing, 2026-12-07)
_UPLOADING = "svg.loadingSvg, button[disabled]:has-text('Replace')"


def upload_finished(root: Any, timeout_ms: int = UPLOAD_FINISH_MS) -> bool:
    """Whether the page's own upload spinner (if it shows one) went away within the time."""
    try:
        root.locator(_UPLOADING).first.wait_for(state="hidden", timeout=timeout_ms)
        return True
    except Exception:
        return False


def _fill_one(root: Any, block: Any, a: Any, pdf: Path, city: Optional[str],
              date_text: Callable[[str], str]) -> tuple[bool, Optional[str], str]:
    if a.type == "file":
        upload = Path(a.value) if a.key in ("transcript", "cover_letter") and a.value else pdf
        box = _inside(block, "input[type=file]")
        if _choose_through_trigger(root, box, upload):
            return True, upload.name, ""
        box.set_input_files(str(upload))
        if not wait_for_upload(root, upload.name) and not _holds_file(box):
            # the page never showed the file and its box let it go: Netflix's resume box ignored it, and helper
            # counted the resume as uploaded until the form refused the submit (2026-12-20)
            return False, upload.name, "the page didn't take the file (it never showed its name)"
        if not upload_finished(root):
            return False, upload.name, "the upload didn't finish"
        return True, upload.name, ""
    if a.type == "textarea":
        _inside(block, "textarea").fill(a.value)
        return True, a.value, ""
    if a.type == "select":
        select = _inside(block, "select")
        if not select.count():
            combo = _inside(block, _COMBOBOX)
            if combo.count():  # an ARIA dropdown with no <select> (Rippling, 2026-11-18)
                return _choose_from_listbox(root, combo, a.value)
        options = [o.strip() for o in select.locator("option").all_inner_texts()]
        if not any(options) and block.locator(_MENU_TOGGLE).count():
            return _choose_from_menu(root, block, a.value)
        index = _pick(a.value, options)
        if index is None:
            return False, a.value, f"no option matches '{a.value}'"
        select.select_option(index=index)
        return True, options[index], ""
    if a.type in ("radio", "multi_select", "boolean"):
        kind = "radio" if a.type == "radio" else "checkbox"
        boxes = _labels(block, kind)
        if not boxes and a.type == "radio" and block.locator("[role=radio]").count():
            return _choose_aria_radio(block, a.value)
        if not boxes and a.type == "multi_select" and block.locator(".cx-select-pill-section").count():
            return _choose_pills(block, [v.strip() for v in a.value.split(";") if v.strip()])
        # an option's own text can end in ";" ("Asian- ... Thailand, and Vietnam;", Port Authority's Jobvite race
        # question, 2026-12-11): the empty piece after it is no choice, and "no option matches ''" left it unfilled
        wanted = [v.strip() for v in a.value.split(";") if v.strip()] if a.type == "multi_select" else [a.value]
        if a.type == "boolean":
            same = " ".join(a.value.strip(" *").split()).lower() == " ".join(a.label.strip(" *").split()).lower()
            if a.value.strip().lower() not in ("yes", "true", "i agree", "agree") and not same:  # "…NDA*" (Shopify)
                return True, None, "left unchecked"
            if not tick(boxes[0][0]):
                return False, a.value, "the site didn't keep the tick"
            return True, "checked", ""
        chosen = []
        for want in wanted:
            index = _pick(want, [label for _, label in boxes])
            if index is None:
                return False, a.value, f"no option matches '{want}'"
            if not tick(boxes[index][0]):
                return False, a.value, f"the site didn't keep the tick on '{boxes[index][1]}'"
            chosen.append(boxes[index][1])
        return True, "; ".join(chosen), ""
    if a.type == "yesno":
        option = "yes" if a.value.strip().lower().startswith("y") else "no"
        button = block.locator(f"button[data-option='{option}']")
        if not button.count():
            button = block.get_by_role("button", name=a.value.strip(), exact=True)
        button.first.click()
        return True, a.value, ""
    if a.type == "combobox":
        field = _inside(block, _ANSWER_INPUTS)
        if a.key == "degree":
            ok, shown = _choose_degree_suggestion(root, field, a.value)
            return ok, shown if ok else a.value, "" if ok else shown
        typed = city if (city and a.key == "location_city") else a.value.split(",")[0]
        ok, shown = _choose_suggestion(root, field, typed, a.value, whole_list=a.key != "location_city")
        return ok, shown if ok else a.value, "" if ok else shown
    if a.type == "date":
        field = _inside(block, _ANSWER_INPUTS)
        field.click()
        field.fill(date_text(a.value))
        # Enter commits a date typed into a picker (Ashby's "Pick date...", which sits in no <form>). In a box that
        # belongs to a form, Enter sends the form: Jobvite's "Today's Date" (a type=date box on the last page) sent
        # both McKinstry applications during review-mode fills (2026-12-04). A native date box needs no key once
        # filled, and Tab commits a picker's date in a form without sending anything.
        if (field.get_attribute("type") or "").lower() not in ("date", "month", "datetime-local"):
            keyboard(root).press("Tab" if field.evaluate("e => !!e.form") else "Enter")
        return True, date_text(a.value), ""
    field = _inside(block, _ANSWER_INPUTS)
    if a.key == "address_street" and (field.get_attribute("aria-autocomplete") == "list"
                                      or field.get_attribute("role") == "combobox"):
        # an address search (Oracle's Address Line 1 on WM's form, 2026-12-01): typed text alone is dropped, and
        # retyping a box that already shows the address emptied it, so a box showing the street is left as it is
        street = a.value.split(",")[0].strip()  # the unit goes in Address Line 2, and it stops the search
        bare = _UNIT_RE.sub("", street).strip() or street
        if _flat(field.input_value()) and _flat(field.input_value()).startswith(_flat(bare)):
            return True, field.input_value(), ""
        hint = getattr(a, "match_hint", None)
        city = re.sub(r"\s*\d{5}(?:-\d{4})?\s*$", "", hint or "").strip()
        # the street with his city after a comma, and no unit: Oracle's address search lists his city and ZIP only
        # then (Vatsal, 2026-12-19: "only if u enter ',seattle' after the address ... a dropdown appears with the
        # zipcode"); then the bare street, then the street with city and ZIP
        tries = list(dict.fromkeys(([f"{bare}, {city}"] if city else []) + [bare] + ([f"{bare} {hint}"] if hint else [])))
        ok, shown, seen = False, "", []
        for words in tries:
            ok, shown = _choose_suggestion(root, field, words, bare, must_have=hint)
            if ok:
                break
            seen.append(shown)
        if not ok:
            field.fill(street)  # never leave the search words in the box
            if all(s.startswith("no suggestion showed") for s in seen):  # a plain box: the street typed is the answer
                return True, street, "typed; " + " / ".join(seen)
        return ok, shown if ok else a.value, "" if ok else " / ".join(seen)
    if a.key == "location_city" and (field.get_attribute("aria-autocomplete") == "list"
                                     or field.get_attribute("role") == "combobox"):
        # a place search that wants one of its suggestions picked (Rippling's Location, 2026-11-18)
        ok, shown = _choose_suggestion(root, field, city or a.value.split(",")[0], a.value)
        return ok, shown if ok else a.value, "" if ok else shown
    if (field.get_attribute("type") or "").lower() == "number":
        # a numbers-only box: "Yes" failed with "Cannot type text into input[type=number]" (Snowflake, 2026-11-19)
        number = re.search(r"\d+(?:\.\d+)?", a.value.replace(",", ""))
        if number is None:
            return False, a.value, f"a numbers-only box can't take '{a.value}'"
        field.fill(number.group(0))
        return True, number.group(0), ""
    field.fill(a.value)
    return True, a.value, ""


def scan_form(url: str, anchors: tuple[str, ...], hosts: tuple[str, ...], timeout_ms: int = 45000) -> tuple[list[FormQuestion], str]:
    """Open the application page in a hidden browser (no profile, nothing typed) and read its questions.
    Returns the questions and the page title."""
    from playwright.sync_api import sync_playwright

    from ..errors import HelperError
    from .common import find_form

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            try:
                page.wait_for_load_state("networkidle", timeout=20000)
            except Exception:
                pass
            form = find_form(page, anchors, hosts=hosts)
            if form is None:
                raise HelperError(f"couldn't find the application form at {url}")
            return discover(form), page.title()
        finally:
            browser.close()
