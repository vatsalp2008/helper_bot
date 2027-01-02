"""The ATS check (Vatsal, 2027-01-01: "make sure almost all keywords are included ... and ATS check passes"): what a parser
reads from the finished PDF, not what helper meant to print."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from helper import ats_check
from helper.cli import app
from helper.config import Paths, load_config
from helper.convert import run_convert
from helper.errors import EXIT_WAITING_FOR_CLAUDE
from helper.latex import compile_tex, find_binary
from helper.master import load_master
from helper.models import Profile, ResumeMetaFile, TailorOutput
from helper.render import ResumeContent, build_content, render_tex, write_tex
from helper.validate import Report

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SAMPLE: dict[str, Any] = json.loads((FIXTURES / "tailor_output_northwind.json").read_text(encoding="utf-8"))
MATCHED = [*SAMPLE["keyword_audit"]["matched"], *SAMPLE["keyword_audit"]["skills_only"]]
runner = CliRunner()
needs_tex = pytest.mark.skipif(find_binary("pdflatex") is None or find_binary("pdftotext") is None,
                               reason="needs pdflatex and pdftotext")


@pytest.fixture
def ready(repo: Path, sample_profile_text: str) -> Path:
    (repo / "data" / "profile.yaml").write_text(sample_profile_text, encoding="utf-8")
    run_convert(Paths(repo), load_config(Paths(repo)))
    return repo


def content_of(root: Path) -> ResumeContent:
    paths = Paths(root)
    meta = ResumeMetaFile.model_validate(yaml.safe_load(paths.resume_meta.read_text(encoding="utf-8")))
    header = Profile.model_validate(yaml.safe_load(paths.profile.read_text(encoding="utf-8"))).header
    return build_content(TailorOutput.model_validate(SAMPLE), load_master(paths, load_config(paths)), meta, header)


def built(content: ResumeContent, folder: Path) -> Path:
    template = Path(__file__).resolve().parents[1] / "templates" / "resume.tex.j2"
    pdf = compile_tex(write_tex(render_tex(content, template), folder / "r.tex")).pdf
    assert pdf is not None
    return pdf


def found(pdf: Path, content: ResumeContent, keywords: list[str]) -> Report:
    report = Report()
    ats_check.check(pdf, content, keywords, report)
    return report


@pytest.mark.parametrize(("written", "read"), [
    ("Cut a query from **~800ms** to ~40ms", "Cut a query from \u223c800ms to \u223c40ms"),
    ("reaching **R\u00b2 of 0.82**", "reaching R\ue003 of 0.82"),
    ("**\u22655** models, 45s\u21920.8s, 20\u00d7", "at least 5 models, 45s to 0.8s, 20x"),
    ('Jan. 2026 -- May 2026, the "core" team\'s', "Jan. 2026 \u2013 May 2026, the \u201ccore\u201d team\u2019s"),
    ("broke with_umask specs", "broke with umask\nspecs"),  # the font draws an underscore as a rule, which isn't text
    ("Re\u0301sume\u0301  parsing", "R\u00e9sum\u00e9 parsing"),
])
def test_text_is_compared_the_way_the_page_prints_it(written: str, read: str) -> None:
    assert ats_check.as_printed(written) == ats_check.plain(read)


def test_a_ligature_or_a_split_word_is_not_the_word() -> None:
    assert ats_check.plain("e\ufb03cient") != ats_check.as_printed("efficient")
    assert ats_check.plain("effi- cient") != ats_check.as_printed("efficient")


@needs_tex
def test_a_finished_resume_reads_whole_and_each_break_is_named(ready: Path, tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    content = content_of(ready)
    pdf = built(content, tmp_path)
    good = found(pdf, content, MATCHED)
    assert good.ok, [str(i) for i in good.errors]
    assert good.ats == {"ok": True, "keywords": 19} and good.to_json()["ats"]["ok"] is True
    (line,) = ats_check.lines(good)
    assert line.startswith("ATS check passed") and "all 19 matched keywords" in line

    page = ats_check.read(pdf) or ""
    breaks = [
        ("(555) 010-0000", "(555) 010\u20130000", "contact", "phone"),  # the longer dash the reference resume has there
        ("alex@example.com", "alex at example.com", "contact", "email"),
        ("Springfield, ST", "Springfield", "contact", "location"),
        ("office hours", "o\ufb03ce hours", "Graduate Teaching Assistant bullet 1", "stops after 'held weekly o'"),
        ("consistent rubrics", "consis- tent rubrics", "Graduate Teaching Assistant bullet 2", "assignments with consis'"),
        ("Spring Boot, Kafka", "Spring Boot, Ka ka", "skills line (Backend and Data)", "spring boot, ka'"),
        ("\nTechnical Skills\n", "\nTechnical Skills Languages\n", "Technical Skills", "heading"),
        ("Jan. 2024 \u2013 Apr. 2024", "Jan. 2024", "Software Development Intern", "'Jan. 2024 -- Apr. 2024'"),
        ("\u2013 May 2027", "", "Education", "'May 2027'"),
        ("\nRelevant Coursework\n", "\n", "Relevant Coursework", "heading"),
    ]
    for old, new, where, says in breaks:
        assert old in page, old
        monkeypatch.setattr(ats_check, "read", lambda _, text=page.replace(old, new): text)
        broken = found(pdf, content, [])
        assert any(i.check == "ats" and i.where == where and says in i.message for i in broken.errors), (old, broken.errors)
        assert broken.ats and broken.ats["ok"] is False

    head, projects, rest = page.partition("\nProjects\n")
    top, experience, jobs = head.partition("\nExperience\n")
    monkeypatch.setattr(ats_check, "read", lambda _: top + projects + rest + experience + jobs)
    assert any("out of order" in i.message for i in found(pdf, content, []).errors)
    monkeypatch.setattr(ats_check, "read", lambda _: page)
    (lost,) = found(pdf, content, ["Kafka", "Scala", "stakeholders"]).errors
    assert lost.where == "keywords" and lost.message.endswith("Scala, stakeholders")
    monkeypatch.setattr(ats_check, "read", lambda _: " \n")
    (empty,) = found(pdf, content, ["Kafka"]).errors
    assert "no text" in empty.message


def test_without_pdftotext_it_only_says_so(ready: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ats_check, "find_binary", lambda name: None)
    report = found(tmp_path / "r.pdf", content_of(ready), MATCHED)
    assert report.ok and [i.check for i in report.warnings] == ["ats"]
    assert report.ats is None and "ats" not in report.to_json() and ats_check.lines(report) == []


@needs_tex
def test_a_resume_a_parser_cannot_read_is_not_finished(ready: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started = runner.invoke(app, ["resume", "--jd-file", str(FIXTURES / "jd_backend_intern.txt"), "--company", "Northwind Labs",
                                  "--role", "Backend SWE Intern"])
    assert started.exit_code == EXIT_WAITING_FOR_CLAUDE, started.output
    (folder,) = (ready / "runs").iterdir()
    grad = json.loads((folder / "tailor_input.json").read_text(encoding="utf-8"))["run"]["grad_date"]
    (folder / "tailor_output.json").write_text(json.dumps({**SAMPLE, "grad_date": grad}), encoding="utf-8")
    real = ats_check.read
    monkeypatch.setattr(ats_check, "read", lambda pdf: (real(pdf) or "").replace("Kafka", "Ka ka"))
    refused = runner.invoke(app, ["continue", folder.name])
    assert refused.exit_code == EXIT_WAITING_FOR_CLAUDE and "[ats] skills line (Backend and Data)" in refused.output
    assert "[ats] keywords: on the resume, but not in the text a parser reads: Kafka" in refused.output
    assert not (ready / "resumes" / folder.name).exists()
    monkeypatch.setattr(ats_check, "read", real)
    done = runner.invoke(app, ["continue", folder.name])
    assert "ATS check passed: a parser reads your contact details" in done.output
    assert json.loads((folder / "validation.json").read_text(encoding="utf-8"))["ats"] == {"ok": True, "keywords": 19}
