"""Any other site (milestone 10): a best-effort adapter that always stops before Submit and never auto-submits.

1. It first looks for a known applicant tracking system behind a company's own careers page (an embedded or linked
   Greenhouse, Lever, Ashby or Workday posting) and hands the posting to that adapter.
2. Otherwise it reads the job description from the page and finds the application form, on the page or behind an
   Apply link. A page that asks you to sign in or create an account is left to Vatsal (rule 8).
3. It reads every question by its label, and fills what helper can answer. Vatsal reviews and submits; helper logs it.
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlparse

from ..htmltext import html_to_text
from ..models import FormQuestion, Job
from ..tracker.db import now_iso
from . import common, dom
from .common import FieldResult, error_text

# Paylocity's apply page (Midland Scientific, 2026-12-28) has no <form>, and its email and phone boxes are plain text
# boxes (#info.email, #info.cellPhone): helper found no form twice and filled nothing
ANCHORS = ("form input[type=email]", "input[type=email]", "form input[type=file]", "form textarea", "input[type=tel]",
           "input[id='info.email']")
_KNOWN = re.compile(
    r"https?://(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/[^\s\"'<>]+"
    r"|https?://jobs(?:\.eu)?\.lever\.co/[\w.-]+/[0-9a-f-]{36}[^\s\"'<>]*"
    r"|https?://jobs\.ashbyhq\.com/[\w.%-]+/[0-9a-f-]{36}[^\s\"'<>]*"
    r"|https?://[\w-]+\.wd\d+\.myworkdayjobs\.com/[^\s\"'<>]*/job/[^\s\"'<>]+"
    r"|https?://wd\d+\.myworkdaysite\.com/[^\s\"'<>]*recruiting/[^\s\"'<>]+/job/[^\s\"'<>]+", re.I)
# Breezy's button says "Apply To Position" (NationsBenefits, 2026-12-17); TalentLink's posting links to its form with
# "Apply for requisition" (Spectrum Brands, 2026-12-20)
_APPLY_RE = re.compile(r"(?i)^\s*(apply|apply now|apply (for|to) (this )?(job|position|role|requisition)|apply here"
                       r"|start (your )?application|i'?m interested)\s*$")
# Gusto's button names the role: "Apply for Robotics Infrastructure Software Intern" (Anyware Robotics, 2026-12-24:
# not taken for Apply, so the fill found no form). Counts only when the rest is the page's own heading.
_APPLY_FOR_RE = re.compile(r"(?i)^\s*apply (?:for|to)(?: the)?\s+(.+?)\s*$")


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[^\w&+#/]+", " ", text or "").lower().split())


def _is_apply(text: str, headings: list[str]) -> bool:
    """A button's whole text is an Apply: the usual wordings, or "Apply for <the posting's heading>". A heading counts
    line by line (Gusto's H1 holds the company, the title, the location and a link on separate lines), and the page
    title counts before " at <company>" or a separator."""
    if _APPLY_RE.match(text or ""):
        return True
    m = _APPLY_FOR_RE.match(text or "")
    if not m:
        return False
    names = {_plain(part) for h in headings for line in (h or "").splitlines()
             for part in [line, *re.split(r"\s+(?:at|\||-|\u2013|\u2014)\s+", line)[:1]]}
    names.discard("")
    return _plain(m.group(1)) in names
_WALL_RE = re.compile(r"(?i)\b(sign in|log in|login|create (an |your )?account|register)\b")

# A job-alert sign-up beside the application is never its form: isolvedhire's Refer.io box ("Sign Up For Job Alerts!":
# name, email, ZIP, a terms box and "Send Me Jobs") was filled in place of the application, which starts with an
# identity check (Capstone Research, 2026-12-23). Its hidden phone box also passed for the form's anchor.
_ALERT_WIDGET_JS = r"""
  // SuccessFactors' career sites: "Create Alert" with "Select how often (in days) to receive an alert" (PACCAR, 2026-12-23)
  const ALERT_BUTTON = /^(send me jobs|subscribe( now)?|sign up for (job )?alerts|get job alerts|create (a )?(job )?alert|set up (a )?job alerts?)$/i;
  const alertWidget = c => {
    if (c.closest('.refer-widget, #refer-widget, #job_piper_alerts_widget')) return true;
    // HiringThing's footer "Get Updates" box: one email box and a send icon, no button (Ventrilo on rippling-ats.com,
    // 2026-12-25: it passed for the application, so Apply for this position was never clicked)
    const foot = c.closest('#careers-page-footer, footer');
    if (foot && foot.querySelectorAll('input:not([type=hidden]), textarea, select').length <= 2) return true;
    const f = c.closest('form');
    return !!f && [...f.querySelectorAll('button, input[type=submit]')]
      .some(b => ALERT_BUTTON.test((b.innerText || b.value || '').replace(/\s+/g, ' ').trim()));
  };
"""

# One entry per question: {key, label, type, required, options}. Each question's wrapper gets data-helper-key, so
# dom.fill_dom_form-style filling finds it again.
DISCOVER_JS = r"""
() => {
  const text = el => el ? (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim() : '';
  const visible = el => !!(el.offsetParent || el.getClientRects().length);
  // range sliders are a video player's seek and volume bars, not questions (Disney's posting page, 2026-11-18)
  const skipType = t => ['hidden', 'submit', 'button', 'reset', 'image', 'search', 'password', 'range', 'color']
    .includes(t);
  // ARIA widgets with no <input> of their own are questions too: Rippling's dropdowns are role=combobox divs, and its
  // rating questions are role=radio divs in a role=radiogroup (apexanalytix, Raptor Maps, 2026-11-18)
  // Oracle's multi-select pills are buttons in a ul role=list ("Check all of the following statements that apply to
  // you:", Honeywell, 2026-11-20): never read, so a required question stayed empty
  const CONTROLS = 'input, select, textarea, [role=combobox], [role=radiogroup], ul.cx-select-pills-container[role=list]';
  const isField = c => ['INPUT', 'SELECT', 'TEXTAREA'].includes(c.tagName);
  // a dropdown's hidden twin that only carries its value and required mark for the form: Workable's
  // <input name="CA_2109" required tabindex="-1" aria-hidden="true"> beside its combobox was read as a second, text
  // question named "CA_2109" (Thorlabs, 2026-12-08)
  // Pinpoint keeps a phone-sized <select> with the same id beside each React-Select box, hidden on a wide screen, so the
  // box around both looked like two questions and its "Country" label was never reached (Wolverine, 2027-01-01)
  const twin = x => (x.tagName === 'INPUT' && x.getAttribute('aria-hidden') === 'true' && x.tabIndex === -1
      && !['radio', 'checkbox', 'file'].includes((x.type || '').toLowerCase()))
    || (x.tagName === 'SELECT' && !!x.id && !visible(x)
        && [...document.querySelectorAll('input[role=combobox]')].some(i => i.id === x.id));
  // a honeypot: a box nobody can see or tab to, which only bots fill in. Breezy's sits in
  // <div aria-hidden="true" style="position:absolute;left:-9999px;opacity:0"> as <input name="hp_7f2b" tabindex="-1">
  // and was read as a question (NationsBenefits, 2026-12-17). A select stays: Select2 hides the real one that way.
  const trap = x => ['INPUT', 'TEXTAREA'].includes(x.tagName) && x.tabIndex === -1
    && !['radio', 'checkbox', 'file'].includes((x.type || '').toLowerCase())
    && (!!x.closest('[aria-hidden=true]') || x.getBoundingClientRect().right <= 0);
  /*ALERT_WIDGET*/
  const all = [...document.querySelectorAll(CONTROLS)].filter(c => {
    if (c.closest('header, nav, footer, [role=search], [role=navigation]')) return false;
    if (alertWidget(c)) return false;
    if (twin(c) || trap(c)) return false;
    if (!isField(c)) {  // a radio group with real inputs, or a combobox wrapping its input, is read by those inputs
      if (c.querySelector('input, select, textarea')) return false;
      if (c.getAttribute('role') === 'radiogroup' && !c.querySelector('[role=radio]')) return false;
      if (c.getAttribute('role') === 'list' && !c.querySelector('.cx-select-pill-section')) return false;
      return visible(c);
    }
    const t = (c.type || '').toLowerCase();
    if (skipType(t)) return false;
    // a box the page turned off with its answer in it isn't to be filled: Hirebridge keeps the email from its first page
    // that way, and typing it again timed out (Advantive, 2027-01-01)
    if (c.disabled && c.tagName !== 'SELECT' && !['radio', 'checkbox', 'file'].includes(t) && (c.value || '').trim()) return false;
    return visible(c) || t === 'file' || t === 'radio' || t === 'checkbox';  // styled controls hide the real input
  });
  // Rippling hides each radio inside a role=radio option named by its aria-labelledby: the value is only "true" or
  // "false" ("...receive text message updates from FieldPulse", 2026-12-08)
  const wrapName = c => {
    const w = c.closest('[role=radio], [role=checkbox]');
    if (!w || w === c) return '';
    const ids = (w.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean);
    return ids.map(id => text(document.getElementById(id))).join(' ').trim() || (w.getAttribute('aria-label') || '').trim();
  };
  const optionLabel = c => text(c.labels && c.labels[0]) || c.getAttribute('aria-label') || wrapName(c) || c.value || '';
  // a widget's own name says nothing about the question: BambooHR labels both upload boxes "file-input", and the
  // cover letter box got the resume (All Options, 2026-11-18); the words next to it name it
  const GENERIC = /^(file[-_ ]?input|file|upload|search|textbox|input|select|combobox|choose)\s*(\.\.\.|…)?$/i;
  const DROP_ZONE = /^(drop|drag|select|choose|browse|upload|attach)\b/i;  // "Drop or select (.doc / .docx / .pdf)"
  // a required mark the stylesheet draws (::after { content: "*" }) isn't in the text: Rippling marks its custom
  // questions that way, and helper took them for optional ones (apexanalytix, 2026-11-18)
  const starred = el => !!el && el.nodeType === 1 && [el, ...el.querySelectorAll('*')].some(x =>
    ['::after', '::before'].some(p => /^["']\s*\*\s*["']$/.test(getComputedStyle(x, p).content || '')));
  let labelEl = null;  // where the label was read, for its drawn mark
  let needed = false;  // a validator's "Required" stands beside the question
  // a group that holds only these boxes names their question: each Oracle radio's own aria-labelledby names its
  // option, so the disability question read as "Yes, I have a disability, or have had one in the past" (Ralliant and
  // Vertiv, 2026-11-19)
  const groupName = members => {
    const g = members[0].closest('[role=radiogroup], [role=group], fieldset');
    if (!g || !members.every(m => g.contains(m))) return '';
    if ([...g.querySelectorAll('input, select, textarea')].some(x => !members.includes(x)
        && !skipType((x.type || '').toLowerCase()))) return '';  // a section's group, not this question's
    const ids = (g.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean);
    const named = ids.map(id => text(document.getElementById(id))).join(' ').trim();
    if (named) { labelEl = document.getElementById(ids[ids.length - 1]); return named; }
    return (g.getAttribute('aria-label') || '').trim();
  };
  // Rails' collection radios: the question's <label for="x_selected_option_uuids"> names no element, and each radio's
  // id is that id plus "_<option>" (Gusto, Anyware Robotics, 2026-12-24: the sponsorship and work-authorization
  // questions both read as "Yes", their first option, and "No" couldn't be picked)
  const prefixLabel = members => {
    const ids = members.map(m => m.id || '');
    if (!ids.every(Boolean)) return '';
    for (const l of document.querySelectorAll('label[for]')) {
      const f = l.getAttribute('for');
      if (!f || document.getElementById(f)) continue;
      if (ids.every(id => id.startsWith(f + '_') || id.startsWith(f + '-'))) { labelEl = l; return text(l); }
    }
    return '';
  };
  // Paylocity gives each question's <label> the same id as its <select>, which names that id in aria-labelledby, so
  // the select has no labels and "itself" is the label (Chartway's Gender, Ethnicity and Veteran Status, 2026-12-25):
  // an id is the box's own only when it finds the box
  const notSelf = c => id => id && (id !== c.id || document.getElementById(id) !== c);
  const labelledBy = c => {
    const ids = (c.getAttribute('aria-labelledby') || '').split(/\s+/).filter(notSelf(c));
    const named = ids.map(id => text(document.getElementById(id))).join(' ').trim();
    return named ? [named, document.getElementById(ids[ids.length - 1])] : null;
  };
  const own = (c, members) => {
    const kind = (c.type || '').toLowerCase();
    // a <label> wrapped around the box itself holds only its icon ("SVGs not supported by this browser."); the
    // element its aria-labelledby names is the question (Workable's dropdowns, Thorlabs, 2026-12-08)
    const wrapped = c.labels && c.labels.length && c.labels[0].contains(c) ? labelledBy(c) : null;
    if (wrapped) { labelEl = wrapped[1]; return wrapped[0]; }
    if (c.labels && c.labels.length && (!['radio', 'checkbox'].includes(kind) || (kind === 'checkbox' && !members))) {
      const words = text(c.labels[0]);  // a lone checkbox's own label is the question ("I agree to the privacy policy")
      if (!(kind === 'file' && DROP_ZONE.test(words))) { labelEl = c.labels[0]; return words; }  // Rippling: drop zone
    }
    const group = members ? groupName(members) : '';
    if (group) return group;
    const pre = members ? prefixLabel(members) : '';
    if (pre) return pre;
    const by = c.getAttribute('aria-labelledby');
    if (by) {
      const ids = by.split(/\s+/).filter(notSelf(c));
      const named = ids.map(id => text(document.getElementById(id))).join(' ').trim();
      if (named) { labelEl = document.getElementById(ids[ids.length - 1]); return named; }
    }
    const aria = c.getAttribute('aria-label') || '';
    if (aria && !members && !GENERIC.test(aria.trim())) return aria;
    return '';
  };
  const wrapper = (members, depth = 6) => {  // the widest ancestor holding these controls and no other question's
    // a radio group's own container first: Rippling hides each input four levels inside its option (2026-11-18)
    const group = members[0].type === 'radio' || members[0].type === 'checkbox'
      ? members[0].closest('[role=radiogroup], [role=group], fieldset') : null;
    // ...but not a section's fieldset: Pinpoint puts all its questions in one, so each Yes/No question marked the same
    // fieldset and only the last was found again (Wolverine, 2027-01-01). One written box beside the choices ("If yes,
    // please explain") still belongs to the question
    const others = group ? [...group.querySelectorAll(CONTROLS)].filter(x => !members.includes(x)
      && !skipType((x.type || '').toLowerCase()) && !twin(x) && !members.some(m => x.contains(m) || m.contains(x))) : [];
    const holds = group && members.every(m => group.contains(m)) && (!others.length
      || (others.length === 1 && others[0].matches('textarea, input:not([type]), input[type=text]')));
    let w = holds ? group.parentElement : members[0].parentElement, best = holds ? group : null;
    for (let i = 0; i < depth && w && w !== document.body; i++, w = w.parentElement) {
      const inside = [...w.querySelectorAll(CONTROLS)].filter(x => !skipType((x.type || '').toLowerCase()) && !twin(x));
      if (inside.some(x => !members.includes(x) && !members.some(m => x.contains(m) || m.contains(x)))) break;
      best = w;
    }
    if (best && members.length > 1 && !members.every(m => best.contains(m))) {
      // Gusto's choices share their box with the question's "Add note (optional)" box, so the widest clean ancestor
      // held only "Yes" and "No" was out of reach (Anyware Robotics, 2026-12-24): the box around every choice
      let up = members[0].parentElement;
      while (up && up !== document.body && !members.every(m => up.contains(m))) up = up.parentElement;
      if (up && up !== document.body) best = up;
    }
    if (best) return best;
    // no wrapper of its own (fields side by side in one parent): a single field is tagged itself, so tagging the
    // next field doesn't overwrite it
    const kind = (members[0].type || '').toLowerCase();
    return members.length === 1 && !['radio', 'checkbox'].includes(kind) ? members[0] : members[0].parentElement;
  };
  const nearbyLabel = (box, members) => {
    const fs = members[0].closest('fieldset');
    if (fs && fs.querySelector('legend') && box.contains(fs)) {
      labelEl = fs.querySelector('legend');
      return text(labelEl);
    }
    for (const el of box.querySelectorAll('legend, label, p, h3, h4, h5, span, div')) {
      if (el.querySelector('input, select, textarea') || members.some(m => m.labels && [...m.labels].some(l => l.contains(el)))) continue;
      // an option's words or a dropdown's shown value aren't the question ("Full Stack", "Select...": Rippling; Pinpoint's
      // Country box shows "United States", and that answer's name was remembered as Washington, 2027-01-01)
      if (members.some(m => el.contains(m)) || el.closest('[role=radio], [role=checkbox], [role=option], [role=listbox], '
                                                        + '[role=combobox], [class*="__single-value"], [class*="__multi-value"]')) continue;
      const t = text(el);
      // a validator's mark isn't the question: Hirebridge's veteran choices read as "Required", optional, and their
      // title, two boxes up, was never reached (Advantive, 2027-01-01)
      if (/^\W*(required|this field is required)\W*$/i.test(t)) { needed = true; continue; }
      if (t && t.length > 1) { labelEl = el; return t; }
    }
    // the question as bare text before its choices, as in Paycor's <div>Gender: <label>...</label>...</div>: it was
    // read as its first choice (Fishbeck's self-identification page, 2026-12-31)
    if (members.length > 1) {
      let bare = '';
      for (const n of box.childNodes) {
        if (n.nodeType === 1 && members.some(m => n.contains(m))) break;
        if (n.nodeType === 3) bare += n.textContent;
      }
      bare = bare.replace(/\s+/g, ' ').trim();
      if (/[a-z]{3}/i.test(bare)) { labelEl = box; return bare; }
    }
    return '';
  };
  // Dropzone keeps its real file box at the end of the page, nameless and away from the "Upload Resume" area it serves,
  // so the resume was never uploaded (Disney's careers site, 2026-11-18): the clickable areas and the hidden boxes come
  // in the same order, and the area's group names the box
  const zoneLabel = c => {
    if (!c.classList || !c.classList.contains('dz-hidden-input')) return '';
    const zone = document.querySelectorAll('.dz-clickable')[[...document.querySelectorAll('input.dz-hidden-input')].indexOf(c)];
    if (!zone) return '';
    let group = zone;  // the widest box around the area that holds no other question: "Upload Resume*" with its mark
    for (let up = zone.parentElement, i = 0; up && up !== document.body && i < 12; up = up.parentElement, i++) {
      if (up.querySelector('input:not([type=hidden]):not(.dz-hidden-input), select, textarea')) break;
      group = up;
    }
    labelEl = group;
    return (group.innerText || '').split('\n').map(s => s.trim()).find(Boolean) || '';
  };
  // Paycor's employers, schools and references are titled sections ("2nd Previous Employer") whose boxes say only "Job
  // Title", "City" or "First Name", and more of their boxes sit in untitled sections after them, up to a ruled line. The
  // title goes before the box's own words: the past jobs got his home city and his availability as their start date, the
  // high school his university, and the references his own name and email (Fishbeck, 2026-12-31)
  const rowTitle = c => {
    // its resume box says only "Upload a text, word or pdf file..."; the section's title is "Apply with a Resume", and
    // beside a Cover Letter box the resume was never attached (Fishbeck, 2026-12-31)
    const up = c.type === 'file' && c.closest('.gnewtonSectionClass');
    if (up) {
      const t = text(up.querySelector('dt.gnewtonSectionTitleClass'));
      return /\bresume\b/i.test(t) ? t : '';
    }
    let s = c.closest('.gnewtonSectionClass[id^=gnewton_section_]');
    for (let i = 0; s && i < 12; i++, s = s.previousElementSibling) {
      const t = s.querySelector('dt.gnewtonSectionTitleClass');
      if (t && text(t)) return /\b(employer|school|college|university|reference)\b/i.test(text(t)) ? text(t) : '';
      if (s.querySelector('hr')) return '';
    }
    return '';
  };
  // a box named only by its tooltip, beside the question it belongs to: Paycor's "Desired Compensation" is a currency
  // list, then an amount box titled "Amount" (read as its "0.00" hint) and a list titled "Frequency"
  const tooltip = c => {
    const t = (c.title || '').trim(), row = c.closest('.gnewtonSectionClass');
    if (!t || !row || t.length > 40) return '';
    const before = [...row.querySelectorAll('label')].filter(l => text(l) && (l.compareDocumentPosition(c) & 4)).pop();
    return before && text(before).toLowerCase() !== t.toLowerCase() ? text(before) + ': ' + t : t;
  };
  const out = [], done = new Set();
  all.forEach((c, n) => {
    if (done.has(c)) return;
    const t = (c.type || '').toLowerCase();
    let members = [c];
    if ((t === 'radio' || t === 'checkbox') && c.name) members = all.filter(x => x.name === c.name && x.type === c.type);
    else if (t === 'radio' || t === 'checkbox') {
      // boxes with no name in one named group are one question: Oracle's race boxes ("Select the races you identify
      // with.") were read one by one, each named by its race, and all left blank (Honeywell, 2026-11-20)
      const g = c.closest('[role=group], [role=radiogroup]');
      if (g && (g.getAttribute('aria-labelledby') || g.getAttribute('aria-label')))
        members = all.filter(x => !x.name && x.type === c.type && x.closest('[role=group], [role=radiogroup]') === g);
    }
    members.forEach(m => done.add(m));
    let box = wrapper(members);
    const role = c.getAttribute('role');
    labelEl = null;
    needed = false;
    let named = (t === 'file' && zoneLabel(c)) || own(c, members.length > 1 || t === 'radio' ? members : null)
      || nearbyLabel(box, members);
    if (!named && role === 'combobox' && GENERIC.test((c.placeholder || c.getAttribute('aria-label') || '').trim())) {
      // a required "Select" nine levels under its question: apexanalytix's AI consent dropdown sits below a long
      // notice on Rippling and was never read, so it stayed empty (2026-12-11)
      const wide = c.getAttribute('aria-required') === 'true' ? wrapper(members, 9) : null;
      named = wide && wide !== box ? nearbyLabel(wide, members) : '';
      // a dropdown's own search box with no name of its own is part of the field beside it (Rippling's phone country
      // code, "Search", was asked of Vatsal as a required question; Raptor Maps, 2026-11-18)
      if (!named) return;
      box = wide;
    }
    if (!named && (t === 'radio' || t === 'checkbox')) {
      // PrismHR gives a question's <label> the id "<field name>_label" and puts it one level above the widest box looked
      // at: eGourmet's three required questions read as raw field names, optional, and were skipped (2026-12-31)
      const wide = wrapper(members, 9), by = c.name && document.getElementById(c.name + '_label');
      if (by && text(by) && !by.querySelector('input, select, textarea')) { named = text(by); labelEl = by; }
      else if (wide !== box) named = nearbyLabel(wide, members);
      if (named && labelEl && wide.contains(labelEl)) box = wide;
    }
    let label = named || tooltip(c) || c.placeholder || c.name || '';
    label = label.replace(/\s+/g, ' ').trim();
    if (!label) return;
    const row = rowTitle(c);
    if (row) label = row + ': ' + label;
    // a question about "this requirement" names it in the text just before its box: IBM's "Can you meet this
    // requirement?" follows "This job role requires the below working arrangement:" and "Hybrid" (2026-12-25)
    if (label.length < 80 && /\b(this|that|these|the above|above) (requirement|condition|arrangement|schedule|expectation)s?\b/i.test(label)) {
      const before = [];
      let at = c;  // the smallest block holding the question's label and its box
      while (at.parentElement && at.parentElement !== document.body && labelEl && !at.contains(labelEl)) at = at.parentElement;
      for (let up = 0; up < 4 && !at.previousElementSibling && at.parentElement; up++) at = at.parentElement;
      for (let el = at.previousElementSibling, i = 0; el && i < 3; el = el.previousElementSibling, i++) {
        if (el.querySelector('input:not([type=hidden]), select, textarea')) break;
        const t = text(el);
        if (t) before.unshift(t);
      }
      if (before.length) label = (before.join(' ') + ' ' + label).replace(/\s+/g, ' ').trim();
    }
    // a date in parts names each box only "Month" or "Day"; the question is the fieldset's legend: IBM's "Please
    // indicate your day and month of birth" came to Claude as two bare "Month" and "Day" boxes (2026-12-25)
    if (/^(month|day|year|mm|dd|yyyy)$/i.test(label)) {
      const fs = c.closest('fieldset');
      const legend = fs && fs.querySelector('legend');
      const q = legend ? text(legend).replace(/\s*\*\s*$/, '').trim() : '';
      if (q && q.toLowerCase() !== label.toLowerCase()) label = q + ': ' + label;
    }
    let type = 'text', options = [], listbox = false;
    if (t === 'file') type = 'file';
    else if (c.tagName === 'SELECT') { type = 'select'; options = [...c.options].map(o => text(o)).filter(o => o && !/^((please )?(select|choose)|--)/i.test(o)); }
    else if (c.tagName === 'TEXTAREA') type = 'textarea';
    else if (role === 'radiogroup') {
      type = 'radio';
      options = [...c.querySelectorAll('[role=radio]')].map(r => (r.getAttribute('aria-label') || text(r)).trim());
    }
    else if (role === 'list') {
      type = 'multi_select';
      options = [...c.querySelectorAll('.cx-select-pill-name')].map(r => text(r)).filter(Boolean);
    }
    else if (role === 'combobox' && !isField(c)) { type = 'select'; listbox = true; }  // its choices open on a click
    else if (t === 'radio') { type = 'radio'; options = members.map(optionLabel); }
    else if (t === 'checkbox') {
      if (members.length > 1) { type = 'multi_select'; options = members.map(optionLabel); }
      else { type = 'boolean'; options = [optionLabel(c) || label]; }
    } else if (t === 'date') type = 'date';
    // a numbers-only box: Jobvite's "Desired Annual Base Salary" (type=number) was read as text, got "Negotiable" and
    // stopped the page (Tyler Technologies, 2026-12-27); the rules give a number box his salary number
    else if (t === 'number') type = 'number';
    // a search box that opens a list: a dropdown when its choices show without typing (discover() opens it to see),
    // a place search otherwise
    // Oracle's cx-select opens a grid (aria-haspopup="grid"; Nationality on Vertiv's form, 2026-11-19)
    // Eightfold's "Country code" names no popup, only the list it controls; typed as text, it rejected the phone
    // number (Boston Scientific, 2026-12-08)
    else if (role === 'combobox' && (/^(listbox|grid)$/.test(c.getAttribute('aria-haspopup') || '')
                                     || c.hasAttribute('aria-controls')
                                     // React-Select 1 says aria-haspopup="false" until it opens: eGourmet's State box
                                     // read as text, and the typed "WA" was gone when helper left it (2026-12-31)
                                     || !!c.closest('.Select-control')
                                     // React-Select 5 says aria-haspopup="true": every dropdown on Pinpoint's form read
                                     // as text (Wolverine, 2027-01-01)
                                     || !!c.closest('[class*="select__control"]'))) listbox = true;
    const required = members.some(m => m.required || m.getAttribute('aria-required') === 'true')
      || needed || /\*|\(required\)/i.test(label) || starred(labelEl) || (box !== c && starred(box))
      || (box !== c && [...box.querySelectorAll('input[required]')].some(twin));  // the twin carries the mark
    let key = 'generic:' + (c.name || c.id || 'field-' + n);
    // two upload boxes can share a name: Oracle calls its resume box and its letter box both "attachment-upload", and the
    // second was dropped, so a form filled in one pass went out without its cover letter (Cummins, EXL, Akamai and others,
    // seen 2027-01-01)
    if (t === 'file' && out.some(o => o.key === key)) key = 'generic:' + (c.id || 'field-' + n);
    if (out.some(o => o.key === key)) return;
    // a written answer's limit: the box's maxlength, or a limit its words or its error give ("Enter a maximum of 200
    // characters." under MAPEI's Oracle career question, 2026-12-25: a 552-character draft was refused at SUBMIT)
    let max = null;
    if (['INPUT', 'TEXTAREA'].includes(c.tagName) && c.maxLength > 0 && c.maxLength < 100000) max = c.maxLength;
    if (!max && ['text', 'textarea'].includes(type)) {
      const around = label + ' ' + ((c.closest('.input-row') || box).innerText || '');
      const m = around.match(/\b(?:max(?:imum)?(?: of)?|up to|no more than|limit(?:ed)? (?:of|to)|at most)\s+(\d{2,5})\s*(?:characters|chars)\b/i)
        || around.match(/\b(\d{2,5})\s*(?:characters|chars)\s*(?:max(?:imum)?|limit|or (?:less|fewer))\b/i);
      if (m) max = parseInt(m[1], 10);
    }
    box.setAttribute('data-helper-key', key);
    // a box that filters its list as one types: what it shows first may be only the start of the list
    const search = c.tagName === 'INPUT' && role === 'combobox' && /^(list|both)$/.test(c.getAttribute('aria-autocomplete') || '');
    out.push({key, label: label.replace(/^\s*\*+\s*/, '').replace(/\s*\*+\s*$/, '').replace(/\s*\(required\)\s*$/i, '').trim(),
              type, required, options, listbox, search, max});
  });
  return out;
}
"""
DISCOVER_JS = DISCOVER_JS.replace("/*ALERT_WIDGET*/", _ALERT_WIDGET_JS)

SUBMIT_WATCH_JS = r"""
() => {
  if (window.__helperSubmitWatch) return;
  window.__helperSubmitWatch = true;
  document.addEventListener('click', e => {
    const b = e.target.closest && e.target.closest('button, input[type=submit], [role=button]');
    // the whole label, so "Apply With LinkedIn", "Apply with Indeed" and "Apply Now" aren't Submit (Fortinet, 2026-11-16)
    const label = (b && (b.innerText || b.value || '')).trim();
    if (b && /^(submit( (my |your )?application)?|send( (my )?application)?|complete application|finish|apply)$/i.test(label))
      window.__helperSubmitClicked = true;
  }, true);
}
"""


@dataclass
class Scan:
    title: str = ""
    company: str = ""
    description: str = ""
    apply_url: Optional[str] = None
    questions: list[FormQuestion] = field(default_factory=list)
    delegate: Optional[str] = None  # a known applicant tracking system's posting link
    login_wall: bool = False
    steps_first: bool = False  # the application opens with steps of its own; its form is read in the window after them
    location: Optional[str] = None
    robot_check: Optional[str] = None  # the site the Apply link led to, when it showed a robot check


_LD_JS = "() => [...document.querySelectorAll('script[type=\"application/ld+json\"]')].map(s => s.textContent)"
_LD_RE = re.compile(r"(?is)<script[^>]*type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>")
_LD_TEXT_KEYS = ("description", "responsibilities", "qualifications", "skills", "experienceRequirements",
                 "educationRequirements")


def _ld_location(place: Any) -> Optional[str]:
    place = place[0] if isinstance(place, list) and place else place
    address = place.get("address") if isinstance(place, dict) else None
    if not isinstance(address, dict):
        return None
    parts = [address.get("addressLocality"), address.get("addressRegion")]
    return ", ".join(p for p in parts if isinstance(p, str) and p.strip() and p.strip().upper() != "UNAVAILABLE") or None


def job_posting_ld(blocks: list[str]) -> Optional[Scan]:
    """The schema.org JobPosting many career sites embed for search engines (title, employer, location, the full
    description). Its employer is the hiring company even on a page a job board shows."""
    for raw in blocks:
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            continue
        items = data if isinstance(data, list) else (data.get("@graph") or [data]) if isinstance(data, dict) else []
        for item in items:
            kind = item.get("@type") if isinstance(item, dict) else None
            if "JobPosting" not in (kind if isinstance(kind, list) else [kind]):
                continue
            texts: list[str] = []
            for p in (item.get(k) for k in _LD_TEXT_KEYS):
                if not (isinstance(p, str) and p.strip() and p.strip().upper() != "UNAVAILABLE"):
                    continue
                part = html_to_text(p)
                # A description that already holds its responsibilities and qualifications read them twice
                # (UHS, 2026-12-10: every keyword and eligibility line came up twice).
                if " ".join(part.split()) not in " ".join(" ".join(texts).split()):
                    texts.append(part)
            org = item.get("hiringOrganization")
            company = org.get("name") if isinstance(org, dict) else org if isinstance(org, str) else ""
            if str(company or "").strip().upper() == "UNAVAILABLE":  # iCIMS hides it (Lettuce, 2026-12-01)
                company = ""
            # A trademark asterisk ("Software Engineer Intern*", UHS, 2026-12-10) isn't part of the role's name.
            title = re.sub(r"[\s*™®]+$", "", str(item.get("title") or "")).strip()
            return Scan(title=title, company=str(company or "").strip(),
                        description="\n\n".join(texts).strip(), location=_ld_location(item.get("jobLocation")))
    return None


def without_label(title: str) -> str:
    """A heading that carries its field label: SuccessFactors career sites show "Title:  Software Engineering Intern
    (NJUS)" (NetJets, 2026-12-14)."""
    return re.sub(r"(?i)^\s*(?:job\s+)?title\s*:\s*", "", title or "")


def labelled_title(text: str) -> str:
    """The role on a page that lists it under a "Job Title" label line: Avature's "General Information" block reads
    "Job Title\nAI Engineering Summer 2027 Internship" while its h1 is only the employer (Synopsys, 2026-12-14)."""
    m = re.search(r"(?im)^[ \t]*job[ \t]+title[ \t]*:?[ \t]*\n[ \t]*(\S[^\n]{2,150}?)[ \t]*$", text or "")
    return m.group(1) if m else ""


def comeet_title(title: str, company: str) -> tuple[str, str]:
    """Comeet's pages are titled "Job opportunity: <role> at <employer>", and its site name is Comeet's own."""
    m = re.match(r"(?i)^\s*job opportunity:\s*(.+?)\s+at\s+([^@]+?)\s*$", title or "")
    return (" ".join(m.group(1).split()), m.group(2).strip()) if m else (title, company)


def jobvite_title(data: dict[str, Any], title: str, company: str) -> tuple[str, str]:
    """(role, employer) on a Jobvite page (McKinstry, 2026-12-04): the h1 is the site's heading ("McKinstry Careers"),
    the role sits in .jv-header (the page title reads "McKinstry Careers - AI Intern"), and the host is Jobvite's own.
    og:title says "McKinstry Co., LLC is looking for AI Intern." when the heading names no employer."""
    role = " ".join((data.get("jv") or "").split())
    if not role:
        m = re.match(r"(?s).+?\s[-|]\s(.+)$", data.get("title") or "")
        role = m.group(1).strip() if m else ""
    head = " ".join((data.get("h1") or "").split())
    m = re.fullmatch(r"(?i)(?:careers?|jobs?)\s+(?:at|with)\s+(.+)|(.+?)\s+(?:careers?|jobs?)", head)
    employer = next((g for g in m.groups() if g), "") if m else ""
    if not employer:
        m = re.match(r"(?s)(.+?)\s+is looking for\b", data.get("ogtitle") or "")
        employer = re.sub(r"(?i)[,\s]+(?:co|company)\.?$", "", _LEGAL_TAIL_RE.sub("", m.group(1)).strip(" ,.")) if m \
            else ""
    return role or title, employer or company


def shout_to_title(name: str) -> str:
    """A company name in capitals with two or more long words reads as a name: "MEYER DISTRIBUTING" is "Meyer
    Distributing"; short acronyms ("IBM", "SAIC") and mixed case stay as they are."""
    words = (name or "").split()
    if len(words) >= 2 and name.isupper() and sum(len(re.sub(r"[^A-Z]", "", w)) >= 4 for w in words) >= 2:
        return " ".join(w.capitalize() if len(w) >= 4 else w for w in words)
    return name


def parse_ref(url: str) -> Optional[str]:
    return url if urlparse(url).scheme in ("http", "https", "file") else None


def known_link(texts: list[str]) -> Optional[str]:
    """The first Greenhouse, Lever, Ashby or Workday posting link among these (iframe sources come first)."""
    for t in texts:
        m = _KNOWN.search(t or "")
        if m:
            return m.group(0).rstrip(").,;")
    return None


def discover(root: Any) -> list[FormQuestion]:
    found = root.evaluate(DISCOVER_JS)
    questions = []
    for f in found:
        if f.get("listbox") and not f["options"]:
            # an ARIA dropdown keeps its choices in a list that opens on a click (Rippling, 2026-11-18): open it to
            # read them, so answers pick one; a place search shows nothing until typed into and stays a text box
            choices = dom.listbox_options(root, f["key"])
            if choices:
                f["type"], f["options"] = "select", choices
        section = "eeoc" if re.search(r"(?i)^(gender|race|ethnicity|veteran|disabilit|hispanic|sex)\b", f["label"]) else "questions"
        questions.append(FormQuestion(label=f["label"], field_name=f["key"], type=f["type"], required=f["required"],
                                      options=f["options"], section=section, max_length=f.get("max"),
                                      searchable=bool(f.get("search")) and f["type"] == "select"))
    return questions


_GENERIC_SITE_NAME = re.compile(r"(?i)^\s*(candidate experience( site)?|careers?( site| page| portal)?|jobs?|job search|"
                                r"job board|career opportunities|recruiting\d*|talent)\s*$")  # recruiting2.ultipro.com
# Hiring sites whose address names only themselves: TalentLink's "emea5-foc" (Spectrum Brands, 2026-12-20), BrassRing's
# "sjobs" (ADM, U. S. Steel, 2026-12-28), Kronos's "secure4", and Hirebridge's "recruit", which replaced the "Advantive"
# the list had right (2027-01-01)
_HOSTS_NAME_NO_EMPLOYER = ("talentlink.com", "brassring.com", "saashr.com", "hirebridge.com")
# "© Copyright 1995-2024 Texas Instruments Incorporated." is Texas Instruments (2026-12-01): both marks, and the
# spelled-out suffix
_COPYRIGHT_RE = re.compile(r"(?:©|\(c\)|Copyright)\s*(?:(?:©|\(c\)|Copyright)\s*)*(?:\d{4}(?:\s*[-–]\s*\d{4})?\s*)?"
                           r"([A-Z][A-Za-z0-9&'. -]{1,60}?)(?:,?\s+(?:Inc|Incorporated|LLC|Ltd|Corp|Corporation|Co)\b\.?|"
                           r"\.|\s+All rights)", re.IGNORECASE)


def site_employer(site: str) -> str:
    """The employer in a site's name: "JPMC Candidate Experience page" is Oracle's site name with JPMC in front
    (2026-11-23)."""
    name = re.sub(r"(?i)\s*[-|:]?\s*candidate experience(?: site| page)?\s*$", "", site or "").strip()
    # a site named by its own address: "Amazon.jobs" is Amazon (2026-11-24)
    return re.sub(r"(?i)^([a-z][\w&-]*)\.(?:jobs|careers|com|io|ai)$", r"\1", name)


_LEGAL_TAIL_RE = re.compile(r"(?i)[,\s]+(?:inc|incorporated|llc|l\.l\.c|ltd|corp|corporation|plc|lp|l\.p)\.?\s*$")


def employer_brand(company: str, url: str, text: str) -> str:
    """The brand a company's own careers site is named for, over a payroll entity in its job data: Disney's
    join.disneycareers.com named "Woodlands Entertainment LLC PAY SVC" for a Disney Entertainment and ESPN internship
    (2026-11-25). Otherwise the name without its legal suffix ("Disney Entertainment & Sports LLC")."""
    name = (company or "").strip()
    for _ in range(2):
        name = _LEGAL_TAIL_RE.sub("", name).strip(" ,.")
    labels = (urlparse(url).hostname or "").lower().split(".")
    site = labels[-2] if len(labels) >= 2 else ""
    brand = re.sub(r"(?:careers?|jobs?)$", "", re.sub(r"^(?:careers?|jobs?|join)", "", site))
    squash = lambda t: re.sub(r"[^a-z0-9]", "", t.lower())  # noqa: E731
    named = len(re.findall(rf"(?i)(?<![\w-]){re.escape(brand)}(?![\w-])", text or "")) if brand else 0
    if len(brand) >= 4 and squash(brand) not in squash(name) and named >= 3:
        return as_spelled(brand, text)
    if len(brand) >= 4 and squash(name) != brand and named \
            and re.fullmatch(rf"(?:careers?|jobs?|join)?{re.escape(brand)}(?:careers?|jobs?)?", squash(name)):
        return as_spelled(brand, text)  # the site's own name: "Corningjobs" is Corning (2026-12-18)
    return name or (company or "").strip()


def as_spelled(name: str, text: str) -> str:
    """A name taken from the site's address, spelled the way the posting spells it: careers.sap.com is "SAP", not
    "Sap" (2026-11-23). Title case when the posting never writes it."""
    # a web or email address is no spelling: accommodations@moodys.com made Moody's "moodys" (2027-01-01)
    found = re.findall(rf"(?i)(?<![\w@./-]){re.escape(name)}(?![\w-]|\.(?:com|net|org|io|ai|co|jobs|careers)\b)", text or "")
    if not found and name[-1:].lower() == "s":  # an address has no apostrophe either
        found = [f.replace("\u2019", "'") for f in
                 re.findall(rf"(?i)(?<![\w-]){re.escape(name[:-1])}['\u2019]s(?![\w-])", text or "")]
    return max(sorted(set(found)), key=found.count) if found else name.title()


def paycor_employer(page_title: str, text: str = "") -> str:
    """Paycor Recruiting's page title names the employer: "Careers | Atlas Oil" (recruitingbypaycor.com, 2026-12-19),
    or just "Elmington" (2026-12-26). A page with no title (Auria, DRC, 2026-12-26) still opens its description with
    "<Employer> is looking to hire" or "<Employer> is looking for"."""
    m = re.match(r"(?i)\s*careers?\s*[|:-]\s*(\S.*?)\s*$", page_title or "")
    if m:
        return m.group(1)
    bare = " ".join((page_title or "").split())
    if bare and len(bare) <= 60 and not _GENERIC_SITE_NAME.match(bare) and not _ROLE_WORD_RE.search(bare):
        return bare
    m = re.search(r"(?m)^\s*(?!(?:We|Our|The|This|You)\b)([A-Z][\w&.,'-]*(?: [A-Z&][\w&.,'-]*){0,4})[\s\xa0]+is "
                  r"looking (?:to hire|for)\b", text or "")
    return m.group(1).strip() if m else ""


# a page title that is a role, not an employer ("AI Projects Intern" on Paycor, 2026-12-19)
_ROLE_WORD_RE = re.compile(r"(?i)\b(intern(ship)?|engineer(ing)?|analyst|developer|scientist|manager|associate|"
                           r"specialist|coordinator|assistant|technician|director|designer|consultant|co-?op|"
                           r"position|opening|jobs?|careers?)\b")


# Paycor's minimum-qualification step before its form (DRC's "Are you 18 years of age or older?", Covation Global's six
# questions, 2026-12-26): each question is a .gnewtonQuestionWrapper with Yes and No as clickable divs, and Continue
# (#saveBtn) stays disabled until every one is answered. helper's form reader saw nothing there and filled nothing.
_PAYCOR_PRESCREEN_JS = r"""() => [...document.querySelectorAll('.gnewtonQuestionWrapper')].map(w => {
  const q = w.querySelector('.gnewtonQuestion'), y = w.querySelector('.gnewtonYes'), n = w.querySelector('.gnewtonNo');
  return {text: ((q && q.innerText) || '').replace(/\s+/g, ' ').trim(), yes: y ? y.id : '', no: n ? n.id : ''};
}).filter(q => q.text && q.yes && q.no)"""


def paycor_prescreen(page: Any) -> list[dict[str, str]]:
    """Paycor's Yes/No questions before its form, as {text, yes, no} (the ids of the two choices); none elsewhere."""
    if "recruitingbypaycor.com" not in (getattr(page, "url", "") or ""):
        return []
    try:
        return list(page.evaluate(_PAYCOR_PRESCREEN_JS) or [])
    except Exception:
        return []


def answer_paycor_prescreen(page: Any, questions: list[dict[str, str]], answers: list[str]) -> bool:
    """Click each question's Yes or No, then Continue. False when a choice or Continue didn't take (left to Vatsal)."""
    try:
        for q, answer in zip(questions, answers):
            page.locator(f'[id="{q["yes"] if answer == "Yes" else q["no"]}"]').click(timeout=5000)
        go = page.locator("#saveBtn, .gnewtonContinueBtn").first
        deadline = time.monotonic() + 5
        while "disabled" in (go.get_attribute("class") or "") and time.monotonic() < deadline:
            page.wait_for_timeout(200)
        if "disabled" in (go.get_attribute("class") or ""):
            return False
        before = page.url
        go.click(timeout=10000)
        try:
            page.wait_for_url(lambda u: u != before, timeout=15000)
        except Exception:
            pass
        page.wait_for_load_state("domcontentloaded", timeout=15000)
        return True
    except Exception:
        return False


_ADP_HEADER_SKIP = re.compile(r"(?i)^(join our talent community|if you are unable to complete this application\b)")


# A page title that names no role: a hiring site's "Jobs" (TalentLink, 2026-12-20). find.real_title and
# hunt.named_job keep the list's title instead.
# a career site's own name, not a role: "Careers | OpenBots Inc.", "Jobs at Acme"
_SITE_TITLE_RE = re.compile(r"(?i)^\s*(?:careers?|jobs?|job openings?)\s*(?:\||:|-|–|\bat\b)")
_ROLE_LINE_RE = re.compile(r"(?im)^\s*(?:job description|job title|position(?: title)?)\s*:\s*(.{4,100}?)\s*$")


def paycor_role_line(text: str) -> str:
    """The role a Paycor posting names in its own text ("Job Description: Junior AI Engineer", "Job Title: ...")."""
    m = _ROLE_LINE_RE.search(text or "")
    role = m.group(1).strip() if m else ""
    return role if role and _ROLE_WORD_RE.search(role) and not _SITE_TITLE_RE.match(role) else ""


PLACEHOLDER_TITLE = re.compile(r"(?i)^\s*(?:jobs?|careers?|job search|search jobs|vacancies|openings|unknown role)\s*$")


def adp_title(title: str, text: str) -> str:
    """ADP Workforce Now's page title is the site's "Career Center | Recruitment" (its "Recruit" read as a recruiting
    role, so the Milwaukee Bucks' Digital Platforms Developer Intern was skipped as not a fit, 2026-12-19). The role
    is the first line of the job's header, above its "Requisition ID"; else the description's "Job Title:" line."""
    if title.strip() and not re.search(r"(?i)\bcareer center\b|\brecruitment\b", title):
        return title
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    header = next((lines[:i] for i, line in enumerate(lines[:15]) if re.match(r"(?i)requisition id\b", line)), [])
    for line in header:
        if not _ADP_HEADER_SKIP.match(line) and len(line) <= 120:
            return line
    m = re.search(r"(?im)^[ \t]*job title:[ \t]*(\S[^\n]*?)[ \t]*$", text)
    return m.group(1) if m else title


_SF_PAGE_TITLE_RE = re.compile(r"(?i)\bJob Details \| (\S.{1,60}?)\s*$")


def sf_site_company(page_title: str, company: str) -> str:
    """SuccessFactors' career sites end the page's title with the employer: "Firmware Software Intern Job Details | CNH"
    on join.cnh.com, read as "Join" from its address, and gainwelltechnologies.com as "Gainwelltechnologies"
    (2026-12-31). Only such a stray or run-together name is replaced; any other stays the name the tracker knows."""
    m = _SF_PAGE_TITLE_RE.search(page_title or "")
    if not m:
        return company
    full = m.group(1).strip()
    named = _LEGAL_TAIL_RE.sub("", full).strip(" ,.")
    flat = lambda t: re.sub(r"[^a-z0-9]", "", t.lower())  # noqa: E731
    for proper in (named, full):
        if flat(proper) == flat(company):
            return proper
    stray = re.fullmatch(r"(?i)\W*(join|work|apply|talent|people|hiring|jobs?|careers?|\w{1,2})\W*", company or "")
    return named if stray and not re.search(rf"(?i)(?<!\w){re.escape(company.strip())}(?!\w)", named) else company


def sf_classic_title(url: str, title: str, company: str, text: str) -> tuple[str, str]:
    """A classic SuccessFactors posting (career8.successfactors.com/career?company=teleflex&career_job_req_id=14912):
    the employer is the link's company, not the host's "Career8", and the heading "Career Opportunities: Software
    Engineering Intern (Summer 2027) (14912)" is the role with the site's words and the requisition number around it
    (Teleflex and Corbion, 2026-12-19)."""
    param = (parse_qs(urlparse(url).query).get("company") or [""])[0]
    # "freemanP1" is Freeman's production site (2026-12-23), and "MoodysProd" is Moody's (2027-01-01)
    param = re.sub(r"(?<=[a-z]{3})P(?:rod)?\d*$", "", param)
    # SAP NS2's tenants end in their data center: career-hcm20.ns2cloud.com/career?company=PSEGHCM20 is PSEG, not
    # the host's "Hcm20" (2026-12-26)
    param = re.sub(r"(?i)(?<=[a-z]{3})HCM\d*$", "", param)
    if re.fullmatch(r"[A-Za-z]{3,24}", param) and (not company or re.fullmatch(r"(?i)career\d*|hcm\d*",
                                                                               company.strip())):
        company = label_employer(param, text)
    # the site's own words before the role; Moody's put "Let's begin!" there
    title = re.sub(r"(?i)^\s*(?:career opportunities\s*:|let['\u2019]s begin\s*!)\s*", "", title)
    title = re.sub(r"\s*\(\d{3,}\)\s*$", "", title)
    return title, company


def label_employer(label: str, text: str) -> str:
    """The employer a career site's host names, without the site's own words: careers-crocsinc.jobs.hr.cloud.sap is
    Crocs, not "Careers Crocsinc" (2026-12-14). A glued "inc", or BMW's German "ag" ("bmwag", 2027-01-01), goes when the
    posting names the bare brand."""
    label = re.sub(r"^(?:careers?|jobs)\s+(?=\S{3})|\s+(?:careers?|jobs)$", "", label)
    bare = re.sub(r"(?i)(?<=\w{3})(?:inc|llc|corp|ag|gmbh)$", "", label)
    named = lambda n: re.search(rf"(?i)(?<![\w-]){re.escape(n)}(?![\w-])", text or "")  # noqa: E731
    if bare != label and named(bare) and not named(label):
        label = bare
    return as_spelled(label, text)


def ukg_employer(homepage: str, text: str) -> str:
    """UKG Pro job boards (recruiting.ultipro.com/<tenant>/...) name the employer only by their footer link to its own
    site (CAS: www.cas.org/careers; Melaleuca: melaleucajobs.com, 2026-11-20): the site's name, as the description
    spells it. "" when the description never names it."""
    host = (urlparse(homepage).hostname or "").removeprefix("www.").removeprefix("careers.").removeprefix("jobs.")
    label = re.sub(r"(?i)(jobs|careers?)$", "", host.split(".")[0]) if host.count(".") >= 1 else ""
    m = re.search(rf"(?i)(?<![\w-]){re.escape(label)}(?![\w-])", text or "") if len(label) >= 2 else None
    return m.group(0) if m else ""


def rippling_employer(url: str, text: str = "") -> str:
    """ats.rippling.com/<employer-slug>/jobs/<id>: the employer, from its slug ("raptor-maps-inc" is Raptor Maps)."""
    parts = [p for p in urlparse(url).path.split("/") if p]
    if not parts or parts[0] in ("jobs", "careers"):
        return ""
    words = [w for w in parts[0].split("-") if w and w.lower() not in ("inc", "llc", "corp", "co", "careers", "jobs")]
    if len(words) == 1:
        # a one-word brand is spelled the way its posting writes it most ("greenlancer" is GreenLancer, 2026-12-17),
        # else as its slug ("apexanalytix")
        spelled = Counter(re.findall(rf"(?i)(?<![\w-]){re.escape(words[0])}(?![\w-])", text or ""))
        return spelled.most_common(1)[0][0] if spelled else words[0]
    return " ".join(w.title() for w in words)


def copyright_owner(text: str) -> str:
    """'Copyright © 2023 Fortinet, Inc. All Rights Reserved.' -> 'Fortinet'."""
    m = _COPYRIGHT_RE.search(text or "")
    name = m.group(1).strip(" ,.") if m else ""
    return "" if not name or name.lower() in ("all", "the") or _GENERIC_SITE_NAME.match(name) else name


_ORACLE_JOB_RE = re.compile(r"(?i)/hcmUI/CandidateExperience/[^/]+/sites/([^/]+)/(?:[^/]+/)*job/([A-Za-z]*\d+)")
# The site's own requisition endpoint, asked from the page (same origin, as the page's scripts do): read-only
_ORACLE_DETAILS_JS = r"""
async ([site, id]) => {
  const finder = `ById;Id="${id}",siteNumber=${site}`;
  const url = '/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?expand=all&onlyData=true&finder='
    + encodeURIComponent(finder);
  try {
    const r = await fetch(url, {headers: {Accept: 'application/json'}});
    if (!r.ok) return null;
    const item = ((await r.json()).items || [])[0];
    return item ? [item.ExternalDescriptionStr, item.ExternalResponsibilitiesStr, item.ExternalQualificationsStr]
      .filter(Boolean) : null;
  } catch (e) { return null; }
}
"""


def oracle_description(page: Any) -> str:
    """The whole posting on an Oracle Candidate Experience page: its description, responsibilities and
    qualifications. The page's JobPosting data carries only the description, so the qualifications were never read
    (Atlantic Health, 2026-11-19: "PharmD student" and its work authorization rule were missed)."""
    m = _ORACLE_JOB_RE.search(urlparse(page.url).path)
    if not m:
        return ""
    try:
        parts = page.evaluate(_ORACLE_DETAILS_JS, [m.group(1), m.group(2)])
    except Exception:
        return ""
    return "\n\n".join(html_to_text(p).strip() for p in parts or [] if isinstance(p, str) and p.strip()).strip()


def read_posting(page: Any) -> tuple[str, str, str]:
    """(role title, company, description) from the page itself."""
    title, company, text = _read_posting(page)
    if "oraclecloud" in (urlparse(page.url).hostname or ""):
        whole = oracle_description(page)
        if len(whole) > len(text):
            text = whole
    return title, company, text


def _read_posting(page: Any) -> tuple[str, str, str]:
    data = page.evaluate(r"""() => {
      const t = el => el ? (el.innerText || '').trim() : '';
      const meta = n => (document.querySelector(`meta[property="${n}"], meta[name="${n}"]`) || {}).content || '';
      // what's on the screen first: ADP MyJobs keeps its privacy statement in a hidden #content, and innerText of a
      // hidden element is all its text, so Brady's posting read as the privacy statement (2026-12-25)
      const shown = e => e.getClientRects().length > 0;
      const mains = [...document.querySelectorAll('main, article, [role=main], #content, .job-description, [class*=description]')];
      const blocks = [...document.querySelectorAll('div, section')].map(d => [t(d).length, d]).sort((a, b) => b[0] - a[0]);
      const shownBlock = blocks.find(b => shown(b[1]));
      const main = mains.find(shown) || (shownBlock ? null : mains[0]);
      const foot = t(document.querySelector('footer')) || (t(document.body) || '').slice(-3000);
      // the first heading on the screen: Breezy's form page starts with its hidden "Application Submitted" heading
      // (NationsBenefits, 2026-12-17)
      const h1 = [...document.querySelectorAll('h1')].find(e => e.getClientRects().length && t(e))
        || document.querySelector('h1');
      return {h1: t(h1), title: document.title, site: meta('og:site_name'),
              ogtitle: meta('og:title'),
              text: t(main) || (shownBlock ? t(shownBlock[1]) : blocks[0] ? t(blocks[0][1]) : t(document.body)),
              footer: foot, homepage: (document.querySelector('.copyright a[href]') || {}).href || '',
              jv: t(document.querySelector('.jv-header'))};
    }""")
    title = without_label(data["h1"] or data["ogtitle"] or data["title"])
    host = (urlparse(page.url).hostname or "").removeprefix("www.").removeprefix("careers.").removeprefix("jobs.")
    label = host.split(".")[0].replace("-", " ") if host else ""
    label = re.sub(r"^lifeat(?=[a-z0-9]{3})", "", label)  # lifeattiktok.com is TikTok's own site (2026-12-04)
    company = site_employer(data["site"] or "") or (label_employer(label, data.get("text") or "") if label else "")
    if _GENERIC_SITE_NAME.match(company) or "oraclecloud" in host:
        # Oracle's "Candidate Experience site" is no employer (Fortinet, 2026-11-16): use the copyright line
        owner = copyright_owner(data.get("footer") or "")
        company = owner or ("" if _GENERIC_SITE_NAME.match(company) else company)
    if host.endswith("rippling.com"):  # "Rippling Recruiting" is the hiring site (Raptor Maps, apexanalytix, 2026-11-18)
        company = rippling_employer(page.url, data.get("text") or "") or company
    if host.endswith(("ultipro.com", "ukg.net")):  # UKG's own host names no employer (CAS, Melaleuca, 2026-11-20)
        company = ukg_employer(data.get("homepage") or "", data["text"])
    if host.endswith("comeet.com"):  # Comeet is the hiring site: "Job opportunity: <role> at VAST Data" (2026-11-30)
        title, company = comeet_title(title, company)
    if host.endswith("jobvite.com"):  # Jobvite is the hiring site: its h1 is "McKinstry Careers" (2026-12-04)
        title, company = jobvite_title(data, title, company)
    if host.endswith("recruitingbypaycor.com"):  # Paycor is the hiring site: "Careers | Atlas Oil" (2026-12-19)
        company = paycor_employer(data["title"], data["text"])  # none found: the list's company stands, never
        # "Recruitingbypaycor" (Elmington, Covation Global, DRC, 2026-12-26)
        if title and (not _ROLE_WORD_RE.search(title) or _SITE_TITLE_RE.match(title)):
            title = ""  # its page title is the employer ("Elmington"), never the role: the list's title stands
        if not title:  # the posting's own line: "Job Description: Junior AI Engineer – Voice AI & Generative AI"
            title = paycor_role_line(data["text"])  # (OpenBots, 2026-12-26: listed as "Careers | OpenBots Inc.")
    if re.match(r"career\d*\.successfactors\.|career\d*\.sapsf\.|career[\w-]*\.ns2cloud\.com$", host):
        title, company = sf_classic_title(page.url, title, company, data["text"])
    company = sf_site_company(data["title"], company)
    if host.endswith(("workforcenow.adp.com", "myjobs.adp.com")):  # ADP is the hiring site: its host and title name
        title, company = adp_title(title, data["text"]), ""  # no employer or role: the list's (or --company's) stands
        # (MyJobs read as the employer "Myjobs" for Brady, Shape and Hendrickson, 2026-12-25)
    if host.endswith(_HOSTS_NAME_NO_EMPLOYER):
        company = ""  # the list's (or --company's) stands
    if PLACEHOLDER_TITLE.match(title):
        title = ""
    company = shout_to_title(company)  # "MEYER DISTRIBUTING" on Paylocity (2026-11-30)
    if not title.strip() or " ".join(title.split()).lower() == " ".join(company.split()).lower():
        title = labelled_title(data["text"]) or title  # Avature's h1 is the employer (Synopsys, 2026-12-14)
    if re.fullmatch(r"(?i)\s*job\s+(?:description|details)\s*", title) or host.endswith("taleo.net"):
        # Taleo's heading is "Job Description"; the role follows it: "Job Description - <role> (260007U1)" (MassDOT).
        # Some Taleo pages lead with the "My Account" box instead (Kaiser Permanente, 2026-12-24)
        m = re.search(r"(?im)^[ \t]*job[ \t]+description[ \t]+-[ \t]+(\S[^\n]*?)[ \t]+\(\w+\)[ \t]*$", data["text"])
        title = m.group(1) if m else title
    text = data["text"].strip()
    try:
        ld = job_posting_ld(page.evaluate(_LD_JS))
    except Exception:
        ld = None
    if ld:  # the page's own JobPosting data names the employer, and its description has no menus or ads
        ld_company = "" if _GENERIC_SITE_NAME.match(ld.company or "") else ld.company  # Oracle names itself
        return ld.title or title.strip(), ld_company or company.strip(), ld.description if readable(
            ld.title, ld.description) else text
    return title.strip(), company.strip(), text


_FORM_SIZE_JS = r"""
() => {
  const visible = el => !!(el.offsetParent || el.getClientRects().length);
  /*ALERT_WIDGET*/
  const fields = [...document.querySelectorAll('input, select, textarea')].filter(c => {
    const t = (c.type || '').toLowerCase();
    return !['hidden', 'submit', 'button', 'reset', 'image', 'search', 'password', 'range', 'color'].includes(t)
      && !c.closest('header, nav, footer, [role=search], [role=navigation]') && !alertWidget(c)
      && (visible(c) || t === 'file');
  });
  const key = fields.some(c => c.type === 'email' || c.type === 'file' || /mail|resume|cv/i.test(c.name || c.id || ''));
  return {count: fields.length, key};
}
"""
_FORM_SIZE_JS = _FORM_SIZE_JS.replace("/*ALERT_WIDGET*/", _ALERT_WIDGET_JS)

# a frame holds the application when one of its anchors (an email, upload, written-answer or phone box) is outside any
# job-alert sign-up: the sign-up's hidden phone box passed for the form (isolvedhire, Capstone Research, 2026-12-23)
_ANCHORED_JS = r"""
anchors => {
  /*ALERT_WIDGET*/
  return anchors.some(a => [...document.querySelectorAll(a)].some(c => !alertWidget(c)));
}
""".replace("/*ALERT_WIDGET*/", _ALERT_WIDGET_JS)


def _has_form(root: Any) -> bool:
    """An application form: several real questions, one of them an email or resume field (not a newsletter box)."""
    try:
        size = root.evaluate(_FORM_SIZE_JS)
    except Exception:
        return False
    return size["count"] >= 3 and size["key"]


# Hirebridge opens its application with a page that only asks for an email address, then Next (Advantive, 2027-01-01).
# helper's reader saw no form there, so nothing was planned ahead and the questions had to be read in the window
_EMAIL_ONLY_JS = r"""
() => {
  const visible = el => !!(el.offsetParent || el.getClientRects().length);
  /*ALERT_WIDGET*/
  const fields = [...document.querySelectorAll('input, select, textarea')].filter(c =>
    !['hidden', 'submit', 'button', 'reset', 'image'].includes((c.type || '').toLowerCase()) && visible(c)
    && !c.closest('header, nav, footer, [role=search], [role=navigation]') && !alertWidget(c));
  return fields.length > 0 && fields.length <= 2 && fields.every(c => c.type === 'email'
    || (c.type === 'text' && /e-?mail/i.test((c.name || '') + ' ' + (c.id || ''))));
}
""".replace("/*ALERT_WIDGET*/", _ALERT_WIDGET_JS)


def _email_step(page: Any) -> Optional[Any]:
    """An application's first page that asks only for an email address and goes on with Next. Never a newsletter or
    job-alert box: those say Subscribe or Submit."""
    for frame in _frames(page):
        try:
            if frame.evaluate(_EMAIL_ONLY_JS) and next_button(frame) is not None:
                return frame
        except Exception:
            continue
    return None


_ROBOT = (r"are you a (human|robot)|verify you are (a )?human|(you are|you're|i'?m) not a robot|"
          r"checking (if the site connection is secure|your browser)|just a moment\.\.\.|"
          r"press (&|and) hold|security check to (continue|access)")
_ROBOT_RE = re.compile(_ROBOT, re.I)
_UNREADABLE_RE = re.compile(r"access denied|403 forbidden|page not found|\b404\b|no longer (available|accepting|open|supported)|"
                            r"browser (is )?not supported|unsupported browser|"
                            r"(job|position|posting) (has been |has |is )?(closed|filled|expired|removed)|"
                            # Amazon's "Sorry, the job you're looking for is not available" over its page of links read
                            # as an open posting of that title (2027-01-01)
                            r"(job|position|posting|opportunity) ((you're|you\u2019re|you are) looking for )?is (currently )?not available|"
                            r"(enable|requires) javascript|" + _ROBOT, re.I)


def readable(title: str, description: str) -> bool:
    """A real job description, not a block page, a closed posting or an empty shell."""
    return len(description) >= 500 and not _UNREADABLE_RE.search(f"{title} {description[:600]}")


def _frames(page: Any) -> list[Any]:
    paycor = paycor_application(page)
    if paycor is not None:  # never the company page's own contact form beside it (Fishbeck, 2026-12-26)
        return [paycor]
    return [page.main_frame] + [f for f in page.frames if f is not page.main_frame]


def _sources(page: Any) -> list[str]:
    """Where a known applicant tracking system could show up: frames first, then links, then the page itself."""
    frames = [f.url for f in page.frames if f is not page.main_frame]
    try:
        links = page.evaluate("() => [...document.querySelectorAll('a[href], iframe[src], form[action]')]"
                              ".map(e => e.href || e.src || e.action)")
    except Exception:
        links = []
    # Phenom's posting pages name the application only in their page data ("applyUrl": United's Workday form, 2026-12-28:
    # the page's one form was its job-alert sign-up, and helper planned his email into it); a Workday link there ends
    # in /apply, and the posting is the part before it
    try:
        embedded = [u.replace("\\/", "/") for u in _APPLY_URL_RE.findall(page.content())]
    except Exception:
        embedded = []
    embedded = [re.sub(r"/apply(?:/[^?#]*)?$", "", u.split("?")[0].split("#")[0]) if "myworkday" in u else u
                for u in embedded]
    return frames + links + embedded + [page.url]


def _form_frame(page: Any) -> Optional[Any]:
    return next((f for f in _frames(page) if _has_form(f)), None)


def step_form(page: Any, timeout_ms: int = 15000) -> Optional[Any]:
    """A later page of an application helper is already in: the frame with the most real fields. Its first page's
    test (an email or resume box) doesn't hold there: Veeva's page 2 asks other things (2026-11-23)."""
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        sizes = []
        for f in _frames(page):
            try:
                sizes.append((f.evaluate(_FORM_SIZE_JS)["count"], f))
            except Exception:
                continue
        best = max(sizes, key=lambda x: x[0], default=(0, None))
        if best[0] >= 1 or time.monotonic() >= deadline:
            return best[1] if best[0] >= 1 else None
        page.wait_for_timeout(500)


def login_wall(page: Any) -> bool:
    """A sign-in or create-account page standing before the form (Vatsal signs in himself; rule 8)."""
    return _login_wall(page)


def _login_wall(page: Any) -> bool:
    try:
        if page.locator("input[type=password]:visible").count():
            return True
        body = page.locator("body").inner_text(timeout=2000)
    except Exception:
        return False
    return bool(_WALL_RE.search(body[:3000])) and _form_frame(page) is None


def scan_posting(url: str, timeout_ms: int = 45000) -> Scan:
    """Read a posting in a hidden browser (no profile, nothing typed): a known system behind it, else the job
    description, the application form and its questions."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            _settle(page)
            return scan_page(page)
        finally:
            browser.close()


def paycor_frame(urls: list[str]) -> str:
    """The Paycor application a company page embeds, as a page of its own: fishbeck.com's ?gnk=apply page holds
    recruitingbypaycor.com/career/SubmitResume.action?clientId=...&id=...&parentUrl=... in a frame, beside the site's
    own contact form (Fishbeck, 2026-12-26: the contact form was planned as the application)."""
    for u in urls:
        p = urlparse(u or "")
        if (p.hostname or "").endswith("recruitingbypaycor.com") and p.path.endswith("/career/SubmitResume.action"):
            query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if k != "parentUrl"]
            return p._replace(query=urlencode(query)).geturl()
    return ""


# Paycor's pages that show postings, not an application
_PAYCOR_POSTINGS = re.compile(r"/career/(CareerHome|CareerHomeSearch|JobIntroduction)\.action$", re.I)


def paycor_application(page: Any) -> Optional[Any]:
    """The frame of a company page that holds its Paycor application, whichever step it shows. None on Paycor's own
    pages, where the page itself is the application, and everywhere else."""
    try:
        main, frames = page.main_frame, page.frames
    except Exception:
        return None
    for f in frames:
        p = urlparse(getattr(f, "url", "") or "")
        if f is not main and (p.hostname or "").endswith("recruitingbypaycor.com") and p.path.startswith("/career/") \
                and not _PAYCOR_POSTINGS.search(p.path):
            return f
    return None


# An employer with U.S. government contracts has Paycor open its application with a page that only explains what comes
# ("Because we do business with the US Government...", Continue), then a voluntary page each for gender and race and for
# veteran status (Fishbeck, 2026-12-31). None of them has an email or resume box, so helper found no form there.
_PAYCOR_STEP_JS = r"""() => {
  const f = document.querySelector('#gnewton-vevraa-form');
  if (!f) return document.readyState === 'loading' ? 'loading' : '';
  return [...f.querySelectorAll('input, select, textarea')].some(e => e.type !== 'hidden' && e.getClientRects().length)
    ? 'asks' : 'intro';
}"""


def paycor_steps(page: Any, timeout_ms: int = 15000) -> Optional[Any]:
    """Paycor's self-identification steps before its form: helper continues past the page that only explains them and
    returns the frame (or Paycor's own page) at the first step that asks something, which is filled like any page of a
    form, then Continue. None when the application has no such steps."""
    def here() -> Optional[Any]:
        found = paycor_application(page)
        if found is None and (urlparse(page.url or "").hostname or "").endswith("recruitingbypaycor.com"):
            return page.main_frame
        return found

    deadline = time.monotonic() + timeout_ms / 1000
    embedded = bool(re.search(r"[?&]gnk=apply\b", getattr(page, "url", "") or ""))
    clicked = False
    while True:
        root = here()
        if root is None and not embedded:
            return None
        try:
            step = root.evaluate(_PAYCOR_STEP_JS) if root is not None else "loading"
            if step == "intro" and not clicked:
                clicked = True
                root.locator("#gnewton-vevraa-form #gnewton-submit").click(timeout=5000)
        except Exception:
            step = "loading"  # between two steps
        if step == "asks":
            return root
        if step == "" or time.monotonic() > deadline:
            return None
        page.wait_for_timeout(300)


def _embedded_paycor(page: Any, scan: Scan) -> bool:
    """A company page that embeds its Paycor application: the application is the frame, never the page's own form."""
    if not re.search(r"[?&]gnk=apply\b", page.url or ""):
        return False
    deadline = time.monotonic() + 10
    while True:
        link = paycor_frame([f.url for f in page.frames])
        if link or time.monotonic() > deadline:
            break
        page.wait_for_timeout(500)
    if not link:
        return False
    scan.apply_url = link
    frame = next((f for f in page.frames if paycor_frame([f.url]) == link), None)
    scan.questions = discover(frame) if frame is not None and _has_form(frame) else []
    try:  # its self-identification steps come first, and only a fill goes through them
        scan.steps_first = not scan.questions and frame is not None and bool(frame.evaluate(_PAYCOR_STEP_JS))
    except Exception:
        pass
    return True


def scan_page(page: Any) -> Scan:
    delegate = known_link(_sources(page))
    if delegate:
        return Scan(delegate=delegate)
    title, company, description = read_posting(page)
    posting = page.url
    scan = Scan(title=title, company=company, description=description, location=_page_location(page))
    # SuccessFactors' career-site builder on the company's own host (jobs.franke.com, workforindiana.in.gov): its Apply
    # is /talentcommunity/apply/<id>/, the account page helper fills as SuccessFactors (2026-12-23: read as a plain
    # company page, so the windows stopped at a sign-in wall)
    try:
        rmk = page.evaluate("() => { const a = [...document.querySelectorAll('a[href*=\"/talentcommunity/apply/\"]')]"
                            ".map(x => x.href).find(h => /\\/talentcommunity\\/apply\\/\\d+/.test(h)); return a || ''; }")
    except Exception:
        rmk = ""
    if rmk:
        scan.apply_url = rmk
        return scan
    if _embedded_paycor(page, scan):
        return scan
    form = _form_frame(page)
    if form is None and jobvite_consent(page):  # Jobvite's data consent before the form (BioMarin, 2026-12-10)
        form = _form_frame(page)
    if form is None:
        opened = _click_apply(page, new_tab=True)
        if opened is not None:
            page = opened
            delegate = known_link(_sources(page))
            if delegate:
                return Scan(delegate=delegate, title=title, company=company, description=description)
            # asked before the robot check: SuccessFactors' sign-in can hold its own "Confirm you are not a robot" box,
            # which a fill leaves to him with the login typed in. The posting itself was read: Moody's and eight BMW
            # roles got no resume over it (2026-12-23)
            if _applies_elsewhere(page.url):
                scan.apply_url = page.url
                return scan
            if robot_check(page):
                scan.robot_check = urlparse(page.url).hostname or page.url
                return scan
            if _embedded_paycor(page, scan):
                return scan
            jobvite_consent(page)
            form = _form_frame(page)
    if form is None:
        scan.login_wall = _login_wall(page)
        # the posting's own page never counts: an email box there is a sign-up for something else
        if not scan.login_wall and (page.url.split("#")[0] != posting.split("#")[0] or not readable(title, description)):
            form = _email_step(page)
        if form is None:
            return scan
    scan.apply_url = page.url
    decline_cookies(page)  # its backdrop blocks the clicks that read the dropdowns' choices (Thorlabs, 2026-12-08)
    scan.questions = discover(form)
    return scan


def _page_location(page: Any) -> Optional[str]:
    try:
        ld = job_posting_ld(page.evaluate(_LD_JS))
    except Exception:
        return None
    return ld.location if ld else None


def robot_check(page: Any) -> bool:
    """A "check you are not a robot" page (Cloudflare and the like). helper never gets past one (rule 6)."""
    try:
        return bool(_ROBOT_RE.search(page.locator("body").inner_text(timeout=3000)[:2000]))
    except Exception:
        return False


def _manual_site(url: str) -> Optional[str]:
    """Taleo, SmartRecruiters or UKG: sites helper never fills (rule 8)."""
    from ..ats import detect_ats
    from . import MANUAL

    return MANUAL.get(detect_ats(url))


def _applies_elsewhere(url: str) -> bool:
    """An Apply button that leads to a site with accounts: iCIMS or SuccessFactors (helper fills them) or one helper
    never fills."""
    from . import icims, successfactors

    return bool(_manual_site(url) or icims.parse_ref(url) or successfactors.is_sf_host(url)
                or successfactors.is_rmk_apply(url))


def _settle(page: Any) -> None:
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    page.wait_for_timeout(800)


# Hirebridge's Apply is javascript:popUp('https://recruit.hirebridge.com/v3/applicationv2/JobApplylogin.aspx?...'), a
# window of its own that helper doesn't watch (Advantive, 2027-01-01): the address in it is opened in this tab instead
_POPUP_RE = re.compile(r"(?i)^javascript:[\s(]*(?:void[\s(]*\d?[\s);]*)?(?:window\.)?(?:open|pop)\w*\(\s*['\"]([^'\"]+)['\"]")


def _popup_address(href: Optional[str], base: str) -> str:
    """The http(s) address a javascript: link opens in a window of its own, else ""."""
    m = _POPUP_RE.match((href or "").strip())
    address = urljoin(base, m.group(1).strip()) if m else ""
    return address if urlparse(address).scheme in ("http", "https") else ""


def _click_apply(page: Any, new_tab: bool = False) -> Optional[Any]:
    """Follow the page's Apply link or button (reading only: nothing is typed) and return the page to read next.
    With new_tab, a link that opens a new tab is clicked the way a person would (job boards often only allow that)
    and the new tab is returned."""
    try:
        headings = page.locator("h1, h2").all_inner_texts()[:20] + [page.title()]
    except Exception:
        headings = []
    # Paycor Recruiting's "Apply for this job" is a div that submits a hidden form (Atlas Oil, 2026-12-19)
    for el in page.locator("a, button, [role=button], div.gnewtonApplyBtn").all()[:400]:
        try:
            if not el.is_visible() or not _is_apply(el.inner_text(timeout=500) or "", headings):
                continue
            href = el.get_attribute("href")
            if new_tab and href and (el.get_attribute("target") or "").lower() == "_blank":
                tab = _open_in_tab(page, el)
                if tab is not None:
                    return tab
            if popup := _popup_address(href, page.url):
                page.goto(popup, wait_until="domcontentloaded")
            elif href and not href.startswith(("#", "javascript")):
                page.goto(urljoin(page.url, href), wait_until="domcontentloaded")
            else:
                el.click()
            _settle(page)
            return page
        except Exception:
            continue
    return None


def _open_in_tab(page: Any, el: Any) -> Optional[Any]:
    try:
        with page.context.expect_page(timeout=10000) as opened:
            el.click()
        tab = opened.value
        tab.wait_for_load_state("domcontentloaded", timeout=30000)
    except Exception:
        return None
    _settle(tab)
    last = None
    for _ in range(6):  # job boards pass through redirect pages: wait until the address stops changing
        if tab.url == last:
            break
        last = tab.url
        tab.wait_for_timeout(1500)
    return tab


_APPLY_URL_RE = re.compile(r"\"apply_?url\"\s*:\s*\"([^\"]+)\"", re.I)
_ANCHOR_RE = re.compile(r"(?is)<a\b([^>]*)>(.*?)</a>")
_HREF_RE = re.compile(r"""href=["']([^"']+)["']""", re.I)


def _apply_links(html: str, base: str) -> list[str]:
    """Where a page's Apply button goes, from its HTML: apply_url values in its data, and links that say Apply."""
    links = [u.replace("\\/", "/") for u in _APPLY_URL_RE.findall(html)]
    for attrs, inner in _ANCHOR_RE.findall(html):
        href = _HREF_RE.search(attrs)
        if href and re.search(r"(?i)\bapply\b", f"{re.sub(r'<[^>]+>', ' ', inner)} {attrs}"):
            links.append(urljoin(base, href.group(1)))
    return links


def read_html(url: str, session: Optional[Any] = None) -> Optional[Scan]:
    """The posting from the page's HTML alone, for sites that turn helper's hidden browser away (Jibe answers it with
    403 Forbidden): its schema.org JobPosting data, and where its Apply button goes."""
    import requests

    session = session or requests.Session()
    try:
        r = session.get(url, timeout=30)
    except requests.RequestException:
        return None
    if r.status_code != 200:
        return None
    html = r.text or ""
    found = job_posting_ld(_LD_RE.findall(html))
    if found is None:
        return None
    links = _apply_links(html, url)
    found.delegate = known_link(links)
    found.apply_url = next((link for link in links if _applies_elsewhere(link)), None)
    return found


def _handed_over(link: str) -> Optional[Job]:
    from . import adapter_for

    adapter = adapter_for(link)
    return adapter.fetch_job(link) if adapter.__name__ != __name__ else None


_WORKABLE_RE = re.compile(r"^https?://apply\.workable\.com/([^/?#]+)/j/([0-9A-Za-z]+)", re.I)


def workable_job(url: str, session: Optional[Any] = None) -> Optional[Job]:
    """A Workable posting from Workable's public posting API. Its links often open the application form (".../apply"),
    whose page has no description and whose title is "Apply" (Serko, 2026-11-24: the company read as "Apply")."""
    import requests

    m = _WORKABLE_RE.match(url or "")
    if not m:
        return None
    account, code = m.groups()
    session = session or requests.Session()
    try:
        r = session.get(f"https://apply.workable.com/api/v2/accounts/{account}/jobs/{code}", timeout=30)
        if r.status_code != 200:
            return None
        data = r.json()
        a = session.get(f"https://apply.workable.com/api/v1/accounts/{account}", timeout=30)
        company = (a.json().get("name") if a.status_code == 200 else None) or None
    except (requests.RequestException, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("title"):
        return None
    places = [p for p in (data.get("locations") or [data.get("location") or {}]) if isinstance(p, dict)
              and not p.get("hidden")]
    location = "; ".join(", ".join(x for x in (p.get("city"), p.get("region") or p.get("country")) if x)
                         for p in places) or None
    if data.get("remote"):
        location = f"{location} (remote)" if location else "Remote"
    parts = [(h, data.get(k)) for h, k in (("", "description"), ("Requirements", "requirements"),
                                          ("Benefits", "benefits"))]
    body = "\n\n".join(f"{h}\n{html_to_text(v)}" if h else html_to_text(v) for h, v in parts if v)
    return Job(url=url, ats="workable", company=company or account, role_title=data["title"], location=location,
               description_text=body, source="workable_api", fetched_at=now_iso(),
               apply_url=f"https://apply.workable.com/{account}/j/{code}/apply")


# Dover hosts startups' postings (app.dover.io/apply/job/<id>, app.dover.com/apply/<company>/<id>). JavaScript draws them
# into a page titled "Dover", so three of them read as company "Dover", title "Dover" (Avary.ai, Zingage, 2026-12-31)
_DOVER_RE = re.compile(r"^https?://(app\.dover\.(?:io|com))/apply/[^/?#]+/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})", re.I)


def dover_job(url: str, session: Optional[Any] = None) -> Optional[Job]:
    """A Dover posting from the public data its own page asks for: the employer, the title, the places and any pay."""
    import requests

    m = _DOVER_RE.match(url or "")
    if not m:
        return None
    session = session or requests.Session()
    try:
        r = session.get(f"https://{m.group(1)}/api/v1/inbound/application-portal-job/{m.group(2)}", timeout=30)
        data = r.json() if r.status_code == 200 else None
    except (requests.RequestException, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("title") or data.get("active") is False:
        return None
    places = []
    for p in data.get("locations") or []:
        name = p.get("name") or (p.get("location_option") or {}).get("display_name") or ""
        places.append(f"Remote ({name})" if name and p.get("location_type") == "REMOTE" else name or "Remote")
    body = html_to_text(data.get("user_provided_description") or "")
    pay = data.get("compensation") or {}
    if pay.get("open_to_sharing_comp") and pay.get("lower_bound"):
        per = {"YEARLY": "per year", "HOURLY": "per hour", "MONTHLY": "per month"}.get(pay.get("salary_range_type") or "", "")
        top = f" - ${pay['upper_bound']:,.0f}" if pay.get("upper_bound") else ""
        body += f"\n\nPay range: ${pay['lower_bound']:,.0f}{top} {per}".rstrip()
    return Job(url=url, ats="dover", company=data.get("client_name") or "Unknown",
               role_title=re.sub(r"^\W+", "", data["title"]).strip(), location="; ".join(dict.fromkeys(places)) or None,
               description_text=body, source="dover_api", fetched_at=now_iso(), apply_url=url)


# A Breezy link that goes straight to the form (".../p/<id>/apply", from the SimplifyJobs list) shows the form alone:
# the posting is its page without "/apply", and its "Apply To Position" button leads to the form (NationsBenefits,
# 2026-12-17)
_BREEZY_APPLY_RE = re.compile(r"(?i)^(https?://[\w-]+\.breezy\.hr/p/[\w-]+)/apply/?(?:[?#].*)?$")


# An Eightfold careers site (jobs.nvidia.com/careers/job/<id>, or <company>.eightfold.ai/careers?pid=<id>) shows the
# posting under its own id, and its Apply button opens the Workday posting by script, so the page has no link to it.
# The site's position data names it (NVIDIA, 2026-12-22: the list's jobs.nvidia.com link was the Workday posting
# JR2031573 he'd applied to the day before, read as a new company-site posting)
_EIGHTFOLD_RE = re.compile(r"^https?://([\w.-]+)/careers(?:/job/(\d+)|/?\?(?:[^#]*&)?pid=(\d+))", re.I)


def eightfold_apply_link(url: str, session: Optional[Any] = None) -> Optional[str]:
    """The Greenhouse, Lever, Ashby or Workday posting an Eightfold careers page applies through, from the site's
    position data, or None (another site, no such position, or Eightfold's own form)."""
    import requests

    m = _EIGHTFOLD_RE.match(url or "")
    if not m:
        return None
    host, pid = m.group(1).lower(), m.group(2) or m.group(3)
    domain = (parse_qs(urlparse(url).query).get("domain") or [""])[0]
    if not domain:
        # jobs.nvidia.com is nvidia.com's site, and so is nvidia.eightfold.ai (the list's link for NVIDIA's Treasury
        # intern, 2026-12-22: the Workday posting JR2031589 he'd applied to the day before)
        parts = host.split(".")
        domain = f"{parts[-3]}.com" if host.endswith(".eightfold.ai") and len(parts) >= 3 else ".".join(parts[-2:])
    session = session or requests.Session()
    try:
        r = session.get(f"https://{host}/api/pcsx/position_details",
                        params={"position_id": pid, "domain": domain, "hl": "en"}, timeout=20)
        data = r.json().get("data") if r.status_code == 200 else None
    except (requests.RequestException, ValueError, AttributeError):
        return None
    if not isinstance(data, dict):
        return None
    action = ((data.get("positionUserActions") or {}).get("applyAction") or {})
    link = known_link([str(action.get("applyUrl") or "")])
    if link and "myworkday" in link:
        link = re.sub(r"/apply(?:/[^?#]*)?$", "", link.split("?")[0].split("#")[0])  # the posting, not its form
    return link


# Avature's application step names the job only by its folder: jobs.siemens.com/en_US/externaljobs/ApplicationMethods
# ?folderId=531926 shows the sign-in, and the description is on .../JobDetail/531926 (three Siemens runs tailored to the
# sign-in page, 2026-12-23)
_AVATURE_APPLY_RE = re.compile(r"(?i)^(https?://[^/?#]+/(?:[\w-]+/)*?)ApplicationMethods\?(?:[^#]*&)?(?:folderId|jobId)=(\d+)")
# (University of Phoenix's uop.avature.net names it jobId: .../ApplicationMethods?jobId=26122, 2026-12-23)


# Jobvite's .../job/<id>/apply is the form alone: the Port Authority's Strategic Analysis run had no description
# (2026-12-23)
_JOBVITE_APPLY_RE = re.compile(r"(?i)^(https?://jobs\.jobvite\.com/[\w-]+/job/\w+)/apply/?(?:[?#].*)?$")
# ClearCompany's /apply is the wizard's first page; the posting is the same link without it (ETC, 2026-12-26: "couldn't
# read a job description")
_CLEARCOMPANY_APPLY_RE = re.compile(
    r"(?i)^(https?://[\w-]+\.clearcompany\.com/careers/jobs/[\w-]+)/apply/?(?:[?#].*)?$")


# Cornerstone's .../requisition/<id>/application?c=<site> is its form, and .../requisition/<id> without it is the
# employee sign-in; the public posting is .../home/requisition/<id> (Farm Bureau, Henkel, MedPro, 2026-12-26: the form's
# text was read as the description)
_CSOD_APPLY_RE = re.compile(r"(?i)^(https?://[\w-]+\.csod\.com/ux/ats/careersite/\d+)/requisition/(\d+)/application/?"
                            r"(\?[^#]*)?")


def posting_page(url: str) -> str:
    """The page that holds the posting's description, for a link that goes straight to its form."""
    m = _CSOD_APPLY_RE.match(url or "")
    if m:
        return f"{m.group(1)}/home/requisition/{m.group(2)}{m.group(3) or ''}"
    m = (_BREEZY_APPLY_RE.match(url or "") or _JOBVITE_APPLY_RE.match(url or "")
         or _CLEARCOMPANY_APPLY_RE.match(url or ""))
    if m:
        return m.group(1)
    m = _AVATURE_APPLY_RE.match(url or "")
    return f"{m.group(1)}JobDetail/{m.group(2)}" if m else url


def fetch_job(url: str, session: Optional[Any] = None, scan: Callable[[str], Scan] = scan_posting) -> Job:
    from ..ats import detect_ats
    from ..errors import HelperError, NeedsUser

    for site, read in (("Workable", workable_job), ("Dover", dover_job)):
        if (job := read(url, session)) is None:
            continue
        # the questions still come from the form itself: without them the plan was empty and the fill typed nothing
        # (Serko, 2026-11-24)
        try:
            form = scan(job.apply_url or url)
        except Exception:
            form = None
        if form is not None and form.robot_check:
            raise NeedsUser(f"{site} showed a \"check you are not a robot\" page for {url}, and helper never gets past "
                            "those (rule 6). Apply in your own browser (`helper assist <run_id>`).")
        return job.model_copy(update={"questions": form.questions if form is not None else []})
    if (link := eightfold_apply_link(url, session)) and (job := _handed_over(link)) is not None:
        return job
    result = scan(posting_page(url))
    if result.robot_check:
        raise NeedsUser(f"This posting's Apply link leads to {result.robot_check}, which shows a \"check you are not a "
                        "robot\" page, and helper never gets past those (rule 6). Open the link in your browser, click "
                        "Apply, and send me the employer's own posting link. To build the resume from this page "
                        "anyway, save its description and run `helper resume --jd-file <file> --company <employer> "
                        "--role <role>`.")
    if result.delegate and (job := _handed_over(result.delegate)) is not None:
        return job
    if not readable(result.title, result.description):
        fallback = read_html(posting_page(url), session)
        if fallback is not None and fallback.delegate and (job := _handed_over(fallback.delegate)) is not None:
            return job
        result = fallback or result
    if not readable(result.title, result.description):
        raise HelperError(f"couldn't read a job description at {url} (the site blocked helper's browser, the posting "
                          "is closed, or the page was empty). Save the description to a file and use `--jd-file`.")
    ats = detect_ats(url)
    company = employer_brand(result.company or "", url, result.description)
    if re.fullmatch(r"(?i)\W*apply(?: now)?\W*", company or ""):  # ClearCompany's APPLY button (2026-12-26): no name,
        company = ""  # so the list's company is used
    text = html_to_text(result.description) if "<" in result.description else result.description
    return Job(url=url, ats=ats if ats != "unknown" else "generic", company=company or "Unknown",
               role_title=result.title or "Unknown role", location=result.location,
               description_text=drop_related_jobs(text),
               questions=result.questions, source="page", fetched_at=now_iso(), apply_url=result.apply_url or url)


# Microsoft's careers site (2026-12-07) shows "Insights from previous hires" (other people's top skills, such as Azure
# Functions) and "Similar jobs" (titles such as "Data Science: PhD Internship Opportunities") under the posting. Read
# as the posting's own words they became technologies it asks for and could read as a degree it asks for, so the text
# ends where the first of them starts (never in the page's first lines).
_RELATED_JOBS_RE = re.compile(r"(?im)^[ \t]*(?:insights from previous hires|similar (?:jobs|positions|openings)|"
                              r"related (?:jobs|positions)|jobs you may (?:also )?(?:be interested in|like)|"
                              r"recommended jobs|people (?:who viewed this job )?also viewed)[ \t]*:?[ \t]*$")


def drop_related_jobs(text: str) -> str:
    m = _RELATED_JOBS_RE.search(text)
    return text[: m.start()].rstrip() if m and m.start() >= 400 else text


_COOKIE_DECLINE_JS = r"""
() => {
  // OneTrust's preference center open over the page, with no Reject button (Coherent's Oracle site, 2026-12-22: its
  // dark backdrop took the click on Next): switch the optional categories off and confirm, the same as declining
  const pc = document.querySelector('#onetrust-pc-sdk');
  const shown = el => { if (!el) return false; const s = getComputedStyle(el), r = el.getBoundingClientRect();
                        return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0; };
  if (shown(pc)) {
    const reject = pc.querySelector('.ot-pc-refuse-all-handler, #onetrust-reject-all-handler');
    if (shown(reject)) { reject.click(); return true; }
    const save = pc.querySelector('.save-preference-btn-handler');
    if (shown(save)) {
      pc.querySelectorAll('input[type=checkbox]:not([disabled])').forEach(c => { if (c.checked) c.click(); });
      save.click();
      return true;
    }
  }
  // its banner over a dark backdrop with only "Cookie Preferences" and "Accept All Cookies" (Coherent, 2026-12-22):
  // open the preferences, where the optional categories can be switched off
  const banner = document.querySelector('#onetrust-banner-sdk');
  if (shown(banner) && shown(document.querySelector('.onetrust-pc-dark-filter'))) {
    const reject = banner.querySelector('#onetrust-reject-all-handler');
    if (shown(reject)) { reject.click(); return true; }
    const prefs = banner.querySelector('#onetrust-pc-btn-handler');
    if (shown(prefs)) { prefs.click(); return 'opened'; }
  }
  // Usercentrics draws its banner inside a shadow root under #usercentrics-root, with "Save Settings", "Deny" and
  // "Accept All" (RWE's SuccessFactors site, 2026-12-28: it lay over the documents, the privacy box and the EEO
  // dropdowns, and the page script couldn't see it)
  // It loads a few seconds after the page: an empty box is still loading (on RWE's Quick Apply page it came up after
  // helper had looked, and covered the uploads anyway)
  for (const host of document.querySelectorAll('#usercentrics-root, #usercentrics-cmp-ui')) {
    const root = host.shadowRoot || host;
    const deny = root.querySelector('[data-testid="uc-deny-all-button"]') || [...root.querySelectorAll('button')]
      .find(x => /^(deny|deny all|decline|decline all|reject all)$/i.test((x.innerText || '').trim()));
    if (shown(deny)) { deny.click(); return true; }
    if (!root.childElementCount) return 'pending';
  }
  // Cookiebot's "Necessary only" beside "Allow selection" and "Allow all cookies" (ENGIE, 2026-12-27)
  const boxes = [...document.querySelectorAll('[role=dialog], [role=alertdialog], [aria-modal=true], [id*=cookie i], ' +
                 '[class*=cookie i], [data-ui*=cookie i], [id*=consent i], [class*=consent i]')]
    .filter(b => /cookie/i.test((b.getAttribute('aria-label') || '') + ' ' + (b.innerText || '').slice(0, 600)));
  for (const b of boxes) {
    const btn = [...b.querySelectorAll('button, [role=button], a')].find(x =>
      /^(decline|reject|refuse|deny)( all)?( optional)?( cookies)?$|^(only )?(necessary|essential|required)( cookies)? only$|^use necessary cookies only$/i
        .test((x.innerText || x.getAttribute('aria-label') || '').trim()));
    if (btn && btn.offsetParent !== null) { btn.click(); return true; }
  }
  return false;
}
"""


def _usercentrics_denied(page: Any) -> bool:
    """Usercentrics' own "Deny" (UC_UI.denyAllConsents, then closeCMP) while it still asks for consent: the same as its
    Deny button, which helper's clicks couldn't reach on RWE's Quick Apply page (2026-12-28, twice)."""
    try:
        if not page.evaluate("() => !!(window.UC_UI && typeof UC_UI.denyAllConsents === 'function' && "
                             "typeof UC_UI.isConsentRequired === 'function' && UC_UI.isConsentRequired())"):
            return False
        page.evaluate("async () => { await UC_UI.denyAllConsents(); "
                      "if (typeof UC_UI.closeCMP === 'function') await UC_UI.closeCMP(); }")
        page.wait_for_timeout(500)
        return True
    except Exception:
        return False


def decline_cookies(page: Any) -> bool:
    """Decline a cookie banner's optional cookies, so it no longer covers the form: Workable's notice laid a backdrop
    over the Submit button (Serko, 2026-11-24). Only a Decline/Reject button inside a box about cookies is clicked."""
    try:
        for _ in range(4):  # OneTrust's preferences open first, then decline there
            if _usercentrics_denied(page):
                return True
            clicked = page.evaluate(_COOKIE_DECLINE_JS)
            if clicked == "opened":
                page.wait_for_timeout(800)
                continue
            if clicked == "pending":  # Usercentrics' box is still loading its buttons
                page.wait_for_timeout(1500)
                continue
            if clicked:
                page.wait_for_timeout(500)
                return True
            break
        # a notice the page script can't see (a shadow root): Siemens' "We value your privacy" with "Reject Cookies"
        # stayed over Log in twice (2026-12-23). Playwright's role lookup reaches inside; only a button that names
        # cookies, or "Reject all", is clicked
        named = page.get_by_role("button", name=re.compile(
            r"^\s*(?:(?:reject|decline|refuse)(?: all)?(?: optional)? cookies|(?:reject|decline) all)\s*$", re.I))
        for i in range(min(named.count(), 3)):
            if named.nth(i).is_visible():
                named.nth(i).click(timeout=3000)
                page.wait_for_timeout(500)
                return True
        return False
    except Exception:
        return False


_US_RESIDENCE = re.compile(r"(?i)\bunited states\b|\bU\.?S\.?A\.?\b|\bU\.S\.(?!\w)|^\s*US\b")
# his state and country from the profile, set by the fill: Jobvite's residence list can name regions instead of
# countries ("Europe", "California", "All locations except California & Europe": Barracuda, 2026-12-16)
RESIDENCE: dict[str, Optional[str]] = {"state": None, "country": None}
_US_STATES = {"AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
              "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho",
              "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
              "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
              "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
              "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
              "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
              "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas",
              "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
              "WI": "Wisconsin", "WY": "Wyoming", "DC": "District of Columbia"}


_EXCEPT = re.compile(r"(?i)\b(?:except|excluding|other than|outside(?: of)?)\b")


def _residence() -> tuple[Optional[str], Optional[str]]:
    """(state, country) from the profile: set by the fill, else read here, since the posting is also read before any
    fill (`helper apply`, `--rescan`). Nothing readable leaves both None, and only a U.S. choice gets picked."""
    if not (RESIDENCE.get("state") or RESIDENCE.get("country")):
        try:
            from ..config import Paths, find_root, load_yaml
            from ..models import Profile

            address = Profile.model_validate(load_yaml(Paths(find_root()).profile)).tier1.address
            RESIDENCE.update(state=address.state, country=address.country)
        except Exception:
            pass
    return RESIDENCE.get("state"), RESIDENCE.get("country")


def residence_choice(options: list[str], state: Optional[str], country: Optional[str] = None) -> Optional[str]:
    """His choice in a "location of residence" list: the United States (English first); else the one naming his state;
    else an "all locations except ..." choice that doesn't leave out his state or the U.S. None when unsure (no state
    to check an exception against, or a country other than the U.S.)."""
    if country and not _US_RESIDENCE.search(country):
        return None
    real = [o for o in options if o and not o.lower().startswith("select")]
    name = _US_STATES.get(state.strip().upper(), state.strip()) if state and state.strip() else None
    mine = re.compile(rf"(?i)\b{re.escape(name)}\b") if name else None

    def split(option: str) -> tuple[str, str]:  # ("All locations ", " California & Europe")
        m = _EXCEPT.search(option)
        return (option[:m.start()], option[m.end():]) if m else (option, "")

    def leaves_him_out(excepted: str) -> bool:
        return bool(excepted) and (mine is None or bool(mine.search(excepted)) or bool(_US_RESIDENCE.search(excepted)))

    us = [o for o in real if _US_RESIDENCE.search(split(o)[0]) and not leaves_him_out(split(o)[1])]
    if us:
        return next((o for o in us if re.search(r"(?i)\benglish\b", o)), us[0])
    # a list of languages alone, no places: "Deutsch", "English" (INNIO, 2026-12-23: nothing was picked and the form
    # never opened)
    if real and all(re.fullmatch(r"[^\W\d_]+(?:\s*\([^)]*\))?", o) for o in real):
        english = [o for o in real if re.match(r"(?i)english\b", o)]
        if len(english) == 1:
            return english[0]
    if mine is None:
        return None
    named = [o for o in real if mine.search(split(o)[0]) and not split(o)[1]]
    if named:
        return named[0]
    rest = [o for o in real if re.search(r"(?i)\b(?:all|other|rest of)\b", split(o)[0]) and split(o)[1]
            and not leaves_him_out(split(o)[1])]
    return rest[0] if rest else None


def jobvite_consent(page: Any, wait_ms: int = 10000) -> bool:
    """Jobvite's "Data Consent" step before the form (BioMarin, 2026-12-10): a "Location of Residence and Language"
    list (filled in by the page's script), then the chosen policy's notice with an Accept button. helper picks the
    United States (his profile address), or the region his state is in when the list names regions (Barracuda,
    2026-12-16), and accepts the data notice, as with every privacy acknowledgment (Vatsal, 2026-11-28). No such
    choice, or no Accept button, leaves the page as it is."""
    select = page.locator("select#jv-country-select:visible")
    try:
        if not select.count():
            return False
        end = time.monotonic() + wait_ms / 1000
        options: list[str] = []
        while time.monotonic() < end:
            options = [o.strip() for o in select.first.locator("option").all_inner_texts()]
            if len([o for o in options if o and not o.lower().startswith("select")]) and not any("{{" in o for o in options):
                break
            page.wait_for_timeout(300)
        choice = residence_choice(options, *_residence())
        if not choice:
            return False
        select.first.select_option(label=choice)
        accept = page.locator("form[name=consentForm] button[type=submit]:visible")
        end = time.monotonic() + wait_ms / 1000
        while not accept.count() and time.monotonic() < end:
            page.wait_for_timeout(300)
        if not accept.count():
            return False
        accept.first.click()
        try:
            page.wait_for_load_state("domcontentloaded", timeout=wait_ms)
        except Exception:
            pass
        page.wait_for_timeout(1500)
        return True
    except Exception:
        return False


def _anchored_form(page: Any, timeout_ms: int) -> Optional[Any]:
    """common.find_form's frame, the page itself or a frame it embeds, skipping anchors inside a job-alert sign-up."""
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        for frame in _frames(page):
            try:
                if frame.evaluate(_ANCHORED_JS, list(ANCHORS)):
                    return frame
            except Exception:
                continue
        if time.monotonic() > deadline:
            return None
        page.wait_for_timeout(500)


# passed to Playwright, which runs them as JavaScript: the flag, never an inline "(?i)"
_PROFILE_CHOOSER = re.compile(r"\bcreate your profile\b", re.IGNORECASE)
_MANUAL_ENTRY = re.compile(r"^\s*enter information\s*$", re.IGNORECASE)


def eightfold_manual_entry(page: Any, wait_ms: int = 3000) -> bool:
    """Eightfold's "Create your profile with existing information" chooser after sign-in (Starbucks, 2026-12-23):
    Vatsal chose Manual Entry ("Enter information") over "Upload your resume", and the profile form follows. True when
    helper clicked it."""
    try:
        if not page.get_by_text(_PROFILE_CHOOSER).count():
            return False
        button = page.get_by_role("button", name=_MANUAL_ENTRY).locator("visible=true")
        if not button.count():
            button = page.get_by_text(_MANUAL_ENTRY).locator("visible=true")
        if not button.count():
            return False
        button.first.click(timeout=5000)
        page.wait_for_timeout(wait_ms)
        return True
    except Exception:
        return False


def _profile_form(page: Any) -> Optional[Any]:
    """Eightfold's "Create your profile" form after Manual Entry: names, phone and location in a dialog, with none of
    the boxes ANCHORS look for (Starbucks, 2026-12-23: helper filled 0 of 0 fields and left the site's own guesses,
    his email's user name, in First and Last Name)."""
    try:
        if page.get_by_text(_PROFILE_CHOOSER).count() and page.get_by_label(
                re.compile(r"first name", re.IGNORECASE)).locator("visible=true").count():
            return page.main_frame
    except Exception:
        pass
    return None


def find_form(page: Any, timeout_ms: int = 15000) -> Optional[Any]:
    decline_cookies(page)
    jobvite_consent(page)
    step = paycor_steps(page, timeout_ms)
    if step is not None:
        return step
    form = _anchored_form(page, timeout_ms)
    if form is None and eightfold_manual_entry(page):
        form = _anchored_form(page, min(timeout_ms, 5000)) or _profile_form(page)
    if form is None and _click_apply(page) is not None:
        jobvite_consent(page)  # the consent step can come after the posting's Apply button too
        form = _anchored_form(page, timeout_ms)
        if form is None and eightfold_manual_entry(page):  # the profile chooser after Apply too
            form = _anchored_form(page, min(timeout_ms, 5000)) or _profile_form(page)
    # a banner drawn after the form covers it: Workable's cookie notice came up after the first decline, and its
    # backdrop blocked the clicks that open the dropdowns to read their choices (Thorlabs, 2026-12-08)
    decline_cookies(page)
    return form


def fill_form(root: Any, answers: list[Any], resume_pdf: Path, *, country: Optional[str], city: Optional[str],
              pause: Callable[[], None]) -> list[FieldResult]:
    """Fill every planned answer the page has (found again by its label). Never touches Submit."""
    by_label: dict[str, list[tuple[str, str]]] = {}
    label_of: dict[str, str] = {}

    def tag() -> None:  # reading the form marks each question's box with its key (data-helper-key)
        by_label.clear()
        label_of.clear()
        for f in root.evaluate(DISCOVER_JS):
            label = " ".join(f["label"].lower().split())
            by_label.setdefault(label, []).append((f["key"], f["type"]))
            label_of[f["key"]] = label

    def find(a: Any) -> Any:
        block = root.locator(f"[data-helper-key={json.dumps(a.field, ensure_ascii=False)}]")
        wanted = " ".join(a.label.lower().split())
        # a key numbered by position can name another question on this load: Rippling's input-74 was "Do you
        # currently require Visa Sponsorship?" when planned and "Will you require ... in the future?" in the window,
        # so that one got both answers and the first stayed empty (apexanalytix, 2026-12-11)
        # only a name numbered by position: elsewhere a planned label can differ from the page's for the same box
        # (BambooHR's "Date Available" was FabricTextField-76 on one load and -86 on the next, 2026-12-31)
        positional = bool(re.match(r"generic:(?:input|field|FabricTextField)-\d+$", a.field))
        shown = label_of.get(a.field, wanted)
        # a numbered key on another step of the form: Cornerstone numbers each step's boxes from field-0 again, so a
        # refill typed the later steps' "Full Legal Name:" and "Decline to self identify" into step 1's First Name,
        # Last Name and Email (Chartway, 2026-12-25). A label that only shows the picked value after " * " ("Country *
        # United States") is still the same question.
        stale = positional and bool(wanted) and shown != wanted \
            and (bool(by_label.get(wanted)) or _question_part(shown) != _question_part(wanted))
        if stale or not block.count():
            # a site that names its boxes anew on every load (Rippling, 2026-11-18: name, email and phone were "not
            # found"): the same question is the one with the same label and type, when exactly one has it
            same = by_label.get(wanted, [])
            # a search box planned as a dropdown (its choices were read) reads as a text box again on the page
            keys = [k for k, t in same if t == a.type] or ([k for k, _ in same] if len(same) == 1 else [])
            if len(keys) != 1 and a.type == "file":
                # an upload box holding a file is named for it: Workable kept the earlier window's resume in its
                # draft, and the box read "Replace file" (Thorlabs, 2026-12-08); a form's only upload box is the one
                files = [k for found in by_label.values() for k, t in found if t == "file"]
                keys = files if len(files) == 1 else keys
            if len(keys) == 1:
                block = root.locator(f"[data-helper-key={json.dumps(keys[0], ensure_ascii=False)}]")
            elif stale:  # never another question's box: "field not found" is reported instead
                block = root.locator('[data-helper-key="helper:no-such-field"]')
        return block

    tag()
    results: list[FieldResult] = []
    # a country pick can reset the state list after it (All Options' BambooHR, 2026-11-18: State went back to
    # "-Select-" and the submit failed), so the country goes first; and on Oracle a State pick cleared the ZIP, City
    # and County picked before it (Ralliant, Honeywell, 2026-11-20), so the place goes from the widest to the narrowest
    answers = sorted(answers, key=lambda a: _GEO_ORDER.get(getattr(a, "key", None) or "", len(_GEO_ORDER)))
    for a in answers:
        if a.kind in ("skip", "unknown") or (a.value is None and a.type != "file"):
            continue
        block = find(a)
        if not block.count():
            # an earlier pick made the page draw a section again, without the marks reading put on it: Workable's
            # Notice Period choice redrew the form, and the resume box was "not found" (Thorlabs, 2026-12-08)
            tag()
            block = find(a)
        if not block.count():
            results.append(FieldResult(a.field, a.label, not a.required, None,
                                       "not shown on this form" if not a.required else "field not found on the page"))
            continue
        if getattr(a, "key", None) in _GEO_ORDER and a.value and _same_place(_shown_value(block), a.value):
            # already right (a ZIP pick fills its city and county): picking it again can clear the fields tied to it
            results.append(FieldResult(a.field, a.label, True, _shown_value(block), "already set"))
            continue
        try:
            ok, shown, detail = dom._fill_one(root, block, a, resume_pdf, city, _iso_date)
        except Exception as exc:
            ok, shown, detail = False, a.value, error_text(exc)
        results.append(FieldResult(a.field, a.label, ok, shown, detail))
        pause()
    # a native dropdown whose pick the page dropped later: Avature reloads a dataset question's choices after the
    # pick, and IBM's "Are you a resident of China or South Korea?" read empty when helper clicked Next, though its
    # "No" had been picked (2026-12-25). Pick it once more now that the page has settled.
    for a in answers:
        result = next((r for r in results if r.field == a.field and r.label == a.label), None)
        if a.type != "select" or result is None or not result.ok or not result.value:
            continue
        block = find(a)
        if not block.count():  # a pick since then made the page draw itself again (Hirebridge's Country)
            tag()
            block = find(a)
        select = block.locator("select")
        try:
            if block.count() != 1 or select.count() != 1 or dom.phone_twin(block) is not None or select.first.evaluate(
                    "(s, want) => s.selectedIndex >= 0 && (s.options[s.selectedIndex].text || '').trim() === want",
                    str(result.value).strip()):
                continue
            ok, shown, detail = dom._fill_one(root, block, a, resume_pdf, city, _iso_date)
        except Exception as exc:
            ok, shown, detail = False, a.value, error_text(exc)
        results = [r for r in results if r is not result] + [FieldResult(a.field, a.label, ok, shown, detail)]
    # a place that ended up empty after the others were picked is picked once more, narrowest last
    for a in answers:
        if getattr(a, "key", None) not in ("address_zip", "address_city", "address_county") or not a.value \
                or a.kind in ("skip", "unknown"):
            continue
        block = root.locator(f"[data-helper-key={json.dumps(a.field, ensure_ascii=False)}]")
        if not block.count() or _shown_value(block):
            continue
        try:
            ok, shown, detail = dom._fill_one(root, block, a, resume_pdf, city, _iso_date)
        except Exception as exc:
            ok, shown, detail = False, a.value, error_text(exc)
        results = [r for r in results if r.field != a.field] + [FieldResult(a.field, a.label, ok, shown, detail)]
    try:
        root.evaluate(SUBMIT_WATCH_JS)
    except Exception:
        pass
    return results


_PAYLOCITY_PLACE = "public-candidate-work-history-address-"


def job_places(root: Any, jobs: Callable[[], list[dict[str, Any]]]) -> tuple[list[str], list[str]]:
    """Paylocity's resume reader says United States for every past job. One on the resume that was abroad gets its own
    country, and its city again, since the new country clears it (Kalini Industries in Mumbai, SetPoint, 2027-01-01).
    Returns what it set and what it couldn't, for the log."""
    from ..answers import us_state_name

    wrappers = root.locator(f"[id^='{_PAYLOCITY_PLACE}'][id$='-country-select-wrapper']")
    if not wrappers.count():
        return [], []
    resume, done, missed = jobs(), [], []
    for i in range(min(wrappers.count(), 10)):
        box = wrappers.nth(i)
        row = re.sub(r"\D", "", box.get_attribute("id") or "")
        job = None
        try:
            company = _plain(root.locator(f"[id='workHistory.companyName.{row}']").input_value(timeout=2000))
            job = next((j for j in resume if company and (_plain(j["company"]).startswith(company)
                                                          or company.startswith(_plain(j["company"])))), None)
            place = [p.strip() for p in (job or {}).get("location", "").split(",") if p.strip()]
            if len(place) < 2 or us_state_name(place[-1]) or box.inner_text(timeout=2000).strip() == place[-1]:
                continue
            shown = root.locator(f"[id='{_PAYLOCITY_PLACE}{row}-country-dropdown-list-container']")
            menu = shown.locator(".pcty-input-select__menu-list")
            # the first click after another box was typed in only leaves that box, and the row kept United States with
            # nothing said (SetPoint, 2027-01-01): clicked again until the list is there
            for _ in range(3):
                box.click(timeout=5000)
                try:
                    menu.wait_for(state="visible", timeout=1000)
                    break
                except Exception:
                    continue
            # the list draws only the rows in view: scrolled down until the country's row is there
            pick = shown.locator(f"[role=listitem][title={json.dumps(place[-1])}]")
            for _ in range(80):
                if pick.count() or menu.evaluate("e => { const at = e.scrollTop; e.scrollTop += 200; return e.scrollTop === at; }",
                                                 timeout=2000):
                    break
                time.sleep(0.06)
            pick.first.click(timeout=3000)
            city = root.locator(f"[id='{_PAYLOCITY_PLACE}{row}-locality']")
            city.wait_for(state="visible", timeout=5000)
            if not city.input_value().strip():
                city.fill(place[0])
            done.append(f"{job['company']}: {place[-1]}")
        except Exception:
            if job is not None:  # the row keeps the page's own country
                missed.append(f"{job['company']}: {job.get('location', '')}")
    return done, missed


def job_details(root: Any, jobs: Callable[[], list[dict[str, Any]]]) -> list[FieldResult]:
    """Paylocity's resume reader fills each past job's company, position, dates and duties, never why it ended. PURIS
    requires that in every row, and helper asked about the first row only (2027-01-01). A required "Reason for Leaving"
    gets its job's own, and a required "Responsibilities" the reader left empty gets the resume's bullets. Returns what
    went in, and as not filled: a required box without an answer, and a row that is no job on the resume."""
    companies = root.locator("input[id^='workHistory.companyName.']")
    if not companies.count():
        return []
    required = {f["key"] for f in root.evaluate(DISCOVER_JS) if f.get("required")}
    resume, results = jobs(), []
    for i in range(min(companies.count(), 10)):
        row = (companies.nth(i).get_attribute("id") or "").rsplit(".", 1)[-1]

        def box(column: str, row: str = row) -> Any:
            return root.locator(f"[id='workHistory.{column}.{row}']")

        try:
            company, title = _plain(box("companyName").input_value(timeout=2000)), _plain(
                box("position").input_value(timeout=2000))
            if not company and not title:
                continue  # nothing was read into this row: the form's own required marks hold it
            job = _job_named(company, title, resume)
            if job is None:
                results.append(FieldResult(f"employment-row-{row}", f"Work history {int(row) + 1}", False, None,
                                           "its company and position match no job on the resume"))
                continue
            for column, name in (("responsibilities", "Responsibilities"), ("reasonForLeaving", "Reason for Leaving")):
                target, value = box(column), job.get(column) or ""
                if f"generic:workHistory.{column}.{row}" not in required or not target.count() \
                        or target.input_value(timeout=2000).strip():
                    continue
                if value:
                    target.fill(value, timeout=5000)
                filled = bool(value) and target.input_value(timeout=2000).strip() == value.strip()
                results.append(FieldResult(f"employment-row-{row}-{column}", f"{name} ({job['company']})", filled,
                                           value or None, "" if filled else "the form didn't keep it" if value else
                                           "required, and only Vatsal knows it"))
        except Exception as exc:
            results.append(FieldResult(f"employment-row-{row}", f"Work history {row}", False, None, error_text(exc)))
    return results


def _job_named(company: str, title: str, jobs: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """The resume's job a row shows, by company and position; he held two at Kalini Industries."""
    def same(shown: str, name: str) -> bool:
        own = _plain(name)
        return bool(shown and own) and (own.startswith(shown) or shown.startswith(own))

    there = [j for j in jobs if same(company, j["company"])]
    titled = [j for j in there or jobs if same(title, j["title"])]
    return titled[0] if titled else there[0] if len(there) == 1 and not title else None


def _question_part(label: str) -> str:
    """A label without the value some widgets show after it ("country * united states" -> "country")."""
    return label.split(" * ")[0].strip(" *")


_GEO_ORDER = {"address_country": 0, "address_state": 1, "address_zip": 2, "address_city": 3, "address_county": 4}


_FILLED_JS = r"""
b => {
  // the phone-sized copy of a React-Select box holds "blank" before any pick (Pinpoint's State, 2027-01-01)
  const copy = e => e.tagName === 'SELECT' && !!e.id && !e.getClientRects().length
    && [...b.querySelectorAll('input[role=combobox]')].some(i => i.id === e.id);
  const els = (b.matches('input, textarea, select') ? [b] : [...b.querySelectorAll('input:not([type=hidden]), textarea, select')])
    .filter(e => !copy(e));
  const has = e => (e.type === 'radio' || e.type === 'checkbox') ? e.checked
    : e.type === 'file' ? !!(e.files && e.files.length)
    : e.tagName === 'SELECT' ? e.selectedIndex > 0 || (e.value || '').trim() !== ''
    : (e.value || '').trim() !== '';
  if (els.some(has)) return true;
  if (b.querySelector('[aria-checked=true], [aria-selected=true][role=option]')) return true;
  // an upload shows its file's name; the box's own hint (".pdf, .doc, .docx, .txt") names no file (Netflix, 2026-12-20)
  if (/[\w)\]-]\.(pdf|docx?|rtf|odt)\b/i.test(b.innerText || '')) return true;
  // a multi-select shows its picks in its own label, never in its hidden input (Disney's PrimeVue box, 2026-12-22)
  const multi = b.querySelector('.p-multiselect-label');
  if (multi && !multi.matches('.p-placeholder, .p-multiselect-label-empty') && (multi.innerText || '').trim()) return true;
  // React-Select 5 keeps its search box empty and shows the pick beside it
  const control = b.closest('[class*="select__control"]') || b.querySelector('[class*="select__control"]');
  const pick = control && control.querySelector('[class*="__single-value"], [class*="__multi-value"]');
  if (pick && (pick.innerText || '').trim()) return true;
  const combo = b.getAttribute('role') === 'combobox' ? b : b.querySelector('[role=combobox]');
  const shown = combo && !combo.matches('input') ? (combo.innerText || '').trim() : '';
  return !!shown && !/^(select|choose|--|search)/i.test(shown);
}
"""


def empty_required(root: Any) -> list[str]:
    """The labels of the form's own required fields that still show nothing. The plan alone can't say: Serko's
    Workable form was read as having no questions, so helper filled nothing and found nothing missing (2026-11-24)."""
    try:
        fields = root.evaluate(DISCOVER_JS)
    except Exception:
        return []
    empty = []
    for f in fields:
        if not f.get("required"):
            continue
        block = root.locator(f"[data-helper-key={json.dumps(f['key'], ensure_ascii=False)}]")
        try:
            if block.count() and not block.first.is_visible():
                continue
            if not block.count() or not block.first.evaluate(_FILLED_JS):
                empty.append(f["label"])
        except Exception:
            continue
    return list(dict.fromkeys(empty))


def shows_answer(root: Any, key: str) -> bool:
    """Whether the box a question was read from is on the page and already shows an answer."""
    block = root.locator(f"[data-helper-key={json.dumps(key, ensure_ascii=False)}]")
    try:
        return block.count() == 1 and block.first.is_visible() and bool(block.first.evaluate(_FILLED_JS))
    except Exception:
        return False


def _shown_value(block: Any) -> str:
    """What a place box shows now: its text box's value, or a dropdown's chosen option."""
    try:
        box = block.locator("input:not([type=hidden]):not([type=checkbox]):not([type=radio])")
        if box.count():  # a React-Select box shows its pick beside the empty search box
            return (box.first.evaluate(dom._SHOWN_JS) or "").strip()
        pick = block.locator("select")
        if pick.count():
            return (pick.first.evaluate("s => s.selectedIndex > 0 ? s.options[s.selectedIndex].text : ''") or "").strip()
    except Exception:
        pass
    return ""


def _same_place(shown: str, wanted: str) -> bool:
    """'Seattle, King, WA' shown for 'Seattle, King, WA' or 'Seattle': the same place."""
    a, b = " ".join(shown.lower().split()), " ".join(wanted.lower().split())
    return bool(a) and (a == b or a.split(",")[0].strip() == b.split(",")[0].strip())


def _iso_date(value: str) -> str:
    """A date box (type=date) takes YYYY-MM-DD."""
    from ..dates import parse_month_year

    m = re.match(r"^\s*(\d{1,2})/(\d{1,2})/(\d{4})\s*$", value)
    if m:
        return f"{m[3]}-{int(m[1]):02d}-{int(m[2]):02d}"
    my = parse_month_year(value.replace(",", "").replace(" 1 ", " "))
    return f"{my.year:04d}-{my.month:02d}-01" if my else value


# A page that says the posting is gone: NetApp's Eightfold site, "The job you are looking for may have closed."
# (2026-12-23: helper left an empty window open for a day)
_CLOSED_RE = re.compile(
    r"(?i)\b(?:the )?(?:job|position|posting|role|opening)s?(?: posting)? you(?:'re| are) (?:looking for|trying to "
    r"(?:view|apply (?:to|for))) (?:may have|has|is|was|have) (?:been )?(?:closed|filled|expired|removed|no longer "
    r"available)|\b(?:this|the) (?:job|position|posting|role|opening|requisition)(?: posting)? (?:is|has been|was) "
    r"(?:closed|filled|expired|removed|no longer (?:available|open|accepting applications))\b|\bno longer accepting "
    r"applications\b|the page you are looking for (?:doesn.t|does not) exist")


def posting_closed(page: Any) -> Optional[str]:
    """The page's own words when it says the posting is gone, else None. Asked only when no form came up."""
    try:
        text = page.locator("body").inner_text(timeout=3000)
    except Exception:
        return None
    m = _CLOSED_RE.search(" ".join((text or "").split()))
    return f"the site says '{m.group(0)}'" if m else None


def no_form_reason(page: Any) -> str:
    """Why `helper fill` found nothing to fill on this page."""
    if _login_wall(page):
        return ("This site asks you to sign in or create an account before its form, and helper never creates "
                "accounts there (rule 8). Sign in and apply in the window yourself; helper watches for the "
                "confirmation and logs it.")
    return ("helper couldn't find an application form on this page, so it filled nothing. Fill it in the window "
            "yourself; helper watches for the confirmation and logs it.")


_SUBMIT_TEXT = re.compile(r"(?i)^\s*(submit( (my |your )?application)?|apply( now)?|send( (my )?application)?|"
                          r"complete application|finish)\s*$")


def submit_buttons(form: Any) -> list[Any]:
    """The form's final Submit buttons: visible, enabled, saying Submit / Apply / Send application."""
    found = []
    buttons = form.locator("button, input[type=submit], [role=button]")
    for i in range(min(buttons.count(), 200)):
        b = buttons.nth(i)
        try:
            if not (b.is_visible() and b.is_enabled()):
                continue
            text = (b.inner_text(timeout=500) or b.get_attribute("value") or "").strip()
        except Exception:
            continue
        if _SUBMIT_TEXT.match(text):
            found.append(b)
    return found


def disabled_submit_buttons(form: Any) -> int:
    """Final Submit buttons the page shows but keeps turned off: Rippling's Apply stays aria-disabled until the site is
    satisfied (apexanalytix, 2026-11-18), which says more than "no Submit button"."""
    count = 0
    buttons = form.locator("button, input[type=submit], [role=button]")
    for i in range(min(buttons.count(), 200)):
        b = buttons.nth(i)
        try:
            if not b.is_visible() or b.is_enabled():
                continue
            text = (b.inner_text(timeout=500) or b.get_attribute("value") or "").strip()
        except Exception:
            continue
        if _SUBMIT_TEXT.match(text):
            count += 1
    return count


# A step button on a form that spans pages ("Page 1 of 3", Veeva, 2026-11-23): the whole label, so "Continue with
# LinkedIn" (a sign-in) never counts, and never a final Submit
_NEXT_TEXT = re.compile(r"(?i)^\s*(next( step| page)?|continue|save (and|&) (continue|next)|proceed)\s*[>›→]?\s*$")


# Whether a button belongs to a cookie notice: Hirebridge's says "Continue", beside the form's "Next" (Advantive,
# 2027-01-01). A box with something to fill in isn't a notice
_IN_COOKIE_NOTICE_JS = r"""
e => {
  for (let b = e.parentElement; b && b !== document.body; b = b.parentElement) {
    if (!b.matches('[role=dialog], [role=alertdialog], [aria-modal=true], [id*=cookie i], [class*=cookie i], ' +
                   '[id*=consent i], [class*=consent i]')) continue;
    if (b.querySelector('input:not([type=checkbox]):not([type=hidden]), select, textarea')) return false;
    if (/cookie/i.test((b.getAttribute('aria-label') || '') + ' ' + (b.innerText || '').slice(0, 600))) return true;
  }
  return false;
}
"""


def next_button(form: Any) -> Optional[Any]:
    """The form's one visible, enabled Next button, when it has no final Submit button yet."""
    if submit_buttons(form):
        return None
    found = []
    buttons = form.locator("button, input[type=submit], input[type=button], [role=button], a[role=button]")
    for i in range(min(buttons.count(), 200)):
        b = buttons.nth(i)
        try:
            if not (b.is_visible() and b.is_enabled()):
                continue
            text = (b.inner_text(timeout=500) or b.get_attribute("value") or "").strip()
            if _NEXT_TEXT.match(text) and not b.evaluate(_IN_COOKIE_NOTICE_JS):
                found.append(b)
        except Exception:
            continue
    return found[0] if len(found) == 1 else None


_SIGNATURE_JS = r"""
() => location.href + '#' + [...document.querySelectorAll('input, select, textarea')]
  .filter(e => e.type !== 'hidden' && (e.offsetParent !== null || e.type === 'file'))
  .map(e => e.name || e.id || e.type).join('|')
"""


def form_signature(page: Any) -> str:
    """What the page's form is now: its address and its fields. A different signature after Next is the next step."""
    parts = []
    for frame in _frames(page):
        try:
            parts.append(frame.evaluate(_SIGNATURE_JS))
        except Exception:
            continue
    return "||".join(parts)


def submit(form: Any) -> bool:
    """Auto-submit (Vatsal, 2026-11-16): click the final Submit once, only when exactly one such button is there."""
    found = submit_buttons(form)
    if len(found) != 1:
        return False
    try:
        # trial first: a banner over the button (Workable's cookie notice, Serko, 2026-11-24) made the click time out
        # and the fill stop; the trial click never presses the button, so nothing can have been sent
        found[0].click(trial=True, timeout=10000)
    except Exception:
        return False
    found[0].click()
    return True


def is_confirmation(page: Any, form: Optional[Any] = None) -> bool:
    return common.is_confirmation(page, form)


def is_submit_request(url: str, method: str) -> bool:
    """Never, on a company's own site: their pages save drafts with the same kind of request (Eightfold posted to an
    'apply' path while helper was still filling, and an unsent application was logged as sent; Boston Scientific,
    2026-11-17). A click on the final Submit button (`submit_clicked`) and the confirmation page decide instead."""
    return False


def submit_clicked(page: Any) -> bool:
    for frame in _frames(page):
        try:
            if frame.evaluate("() => window.__helperSubmitClicked === true"):
                return True
        except Exception:
            continue
    return False
