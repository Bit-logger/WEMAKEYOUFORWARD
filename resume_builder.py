"""The resume as data: made from the profile or by the AI, edited on the page, saved, and downloaded as a Word file.

{name, headline, contact, summary, experience: [{title, company, start, end, points}],
 education: [{qualification, institution, year}], skills, more: [{heading, items}]}
"""
import io
import json
import re
import zipfile
from xml.sax.saxutils import escape

import role_skills

MAX_JOBS, MAX_STUDY, MAX_SKILLS, MAX_POINTS = 12, 8, 30, 10


def _line(value, limit=160):
    return re.sub(r"\s+", " ", value).strip()[:limit] if isinstance(value, str) else ""


def _lines(value, count, limit=400):
    return [x for x in (_line(v, limit) for v in value) if x][:count] if isinstance(value, list) else []


def _rows(value, fields, count):
    out = []
    for raw in value if isinstance(value, list) else []:
        if isinstance(raw, dict):
            row = {f: _line(raw.get(f)) for f in fields}
            if "points" in raw:
                row["points"] = _lines(raw["points"], MAX_POINTS)
            if any(row.values()):
                out.append(row)
    return out[:count]


def clean(raw):
    """Any input as a well-formed resume (only known fields, limited sizes), or None when there is nothing in it."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if not isinstance(raw, dict):
        return None
    jobs = _rows(raw.get("experience"), ("title", "company", "start", "end"), MAX_JOBS)
    more = [{"heading": _line(m.get("heading"), 60), "items": _lines(m.get("items"), MAX_POINTS)}
            for m in (raw.get("more") if isinstance(raw.get("more"), list) else []) if isinstance(m, dict)]
    out = {"name": _line(raw.get("name")), "headline": _line(raw.get("headline"), 120),
           "contact": _line(raw.get("contact"), 300), "summary": _line(raw.get("summary"), 600),
           "experience": [{"points": [], **j} for j in jobs],
           "education": _rows(raw.get("education"), ("qualification", "institution", "year"), MAX_STUDY),
           "skills": _lines(raw.get("skills"), MAX_SKILLS, 60),
           "more": [m for m in more if m["heading"] and m["items"]][:4]}
    return out if any(out.values()) else None


def from_profile(row, profile, saved, role):
    """The resume of someone who has not created or edited one: exactly what the profile says."""
    fit = role_skills.for_profile(role, profile)
    return {"name": row["full_name"] or "", "headline": role,
            "contact": "  ·  ".join(x for x in (row["email"], profile["phone"], profile["location"], profile["linkedin"],
                                                profile["portfolio"]) if x),
            "summary": (saved or {}).get("summary") or "",
            "experience": [{**{k: e.get(k) or "" for k in ("title", "company", "start", "end")},
                            "points": [p for p in (_line(x.lstrip("-•* "), 400)
                                                   for x in (e.get("description") or "").splitlines()) if p]}
                           for e in profile["experience"]],
            "education": [{k: str(e.get(k) or "") for k in ("qualification", "institution", "year")}
                          for e in profile["education"]],
            "skills": [*fit["key_skills"], *fit["other_skills"]], "more": []}


def facts(profile):
    """The profile as text for the AI. Name, email address and phone number stay here: the AI does not need them."""
    out = [f"Job: {e.get('title', '')} at {e.get('company', '')}, {e.get('start', '')} to {e.get('end', '')}. "
           f"{e.get('description', '')}" for e in profile["experience"]]
    out += [f"Education: {e.get('qualification', '')}, {e.get('institution', '')}, {e.get('year', '')}"
            for e in profile["education"]]
    if profile["skills"]:
        out.append("Skills: " + ", ".join(profile["skills"]))
    return "\n".join(out)


def to_check(resume, source):
    """What the person must look at because it is not written in their own text."""
    plain = lambda s: re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()  # noqa: E731
    known, numbers = f" {plain(source)} ", set(re.findall(r"\d+", source))
    names = [e[k] for e in resume["experience"] for k in ("title", "company")]
    names += [e[k] for e in resume["education"] for k in ("qualification", "institution")]
    out = [n for n in names if n and f" {plain(n)} " not in known]
    parts = {k: v for k, v in resume.items() if k not in ("name", "contact")}
    out += sorted({n for n in re.findall(r"\d+", json.dumps(parts, ensure_ascii=False)) if n not in numbers}, key=int)
    return list(dict.fromkeys(out))[:12]


# ------------------------------------------------------------------ Word --
_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
_FONT = {"classic": "Georgia"}
_COLOUR = {"modern": "5342D6", "classic": "1B1D33", "minimal": "0E9D85"}


def _p(text, style="", bold="", prefix=""):
    look = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    runs = f'<w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">{_xml(bold)}</w:t></w:r>' if bold else ""
    return f'<w:p>{look}{runs}<w:r><w:t xml:space="preserve">{_xml(prefix + text)}</w:t></w:r></w:p>'


def _xml(text):
    return escape(re.sub(r"[^\t\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "", text))


def word(resume, template="modern"):
    """The resume as the bytes of a .docx file."""
    body = [_p(resume["name"], "Title"), _p(resume["headline"], "Subtitle"), _p(resume["contact"], "Contact")]
    if resume["summary"]:
        body += [_p("Summary", "Heading1"), _p(resume["summary"])]
    if resume["experience"]:
        body.append(_p("Experience", "Heading1"))
        for e in resume["experience"]:
            body.append(_p(f", {e['company']}" if e["title"] and e["company"] else e["company"], bold=e["title"]))
            dates = " – ".join(x for x in (e["start"], e["end"]) if x)
            body += [_p(dates, "Contact")] if dates else []
            body += [_p(x, "Point", prefix="•  ") for x in e["points"]]
    if resume["education"]:
        body.append(_p("Education", "Heading1"))
        for e in resume["education"]:
            rest = ", ".join(x for x in (e["institution"], e["year"]) if x)
            body.append(_p(f", {rest}" if rest and e["qualification"] else rest, bold=e["qualification"]))
    if resume["skills"]:
        body += [_p("Skills", "Heading1"), _p(", ".join(resume["skills"]))]
    for m in resume["more"]:
        body += [_p(m["heading"], "Heading1"), *(_p(x, "Point", prefix="•  ") for x in m["items"])]

    font, colour = _FONT.get(template, "Calibri"), _COLOUR.get(template, _COLOUR["modern"])

    def style(name, size, extra="", before=0, after=60, indent=""):
        return (f'<w:style w:type="paragraph" w:styleId="{name}"><w:name w:val="{name}"/><w:pPr><w:spacing '
                f'w:before="{before}" w:after="{after}"/>{indent}</w:pPr><w:rPr>{extra}<w:sz w:val="{size}"/></w:rPr></w:style>')
    styles = (f'<w:styles {_W}><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="{font}" w:hAnsi="{font}" '
              f'w:cs="{font}"/><w:sz w:val="21"/></w:rPr></w:rPrDefault></w:docDefaults>'
              + style("Title", 40, "<w:b/>", after=20) + style("Subtitle", 24, f'<w:color w:val="{colour}"/>', after=20)
              + style("Contact", 19, '<w:color w:val="5A5E73"/>')
              + style("Heading1", 24, f'<w:b/><w:color w:val="{colour}"/>', before=240, after=80).replace(
                  'w:val="Heading1"/>', 'w:val="heading 1"/>', 1)
              + style("Point", 21, indent='<w:ind w:left="284" w:hanging="284"/>', after=40) + "</w:styles>")
    ooxml = "http://schemas.openxmlformats.org/"
    head = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    types = "application/vnd.openxmlformats-officedocument.wordprocessingml."
    files = {
        "[Content_Types].xml": f'<Types xmlns="{ooxml}package/2006/content-types"><Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" '
        f'ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="{types}document.main+xml"/>'
        f'<Override PartName="/word/styles.xml" ContentType="{types}styles+xml"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="{ooxml}package/2006/relationships"><Relationship Id="r1" Type="{ooxml}'
        'officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/_rels/document.xml.rels": f'<Relationships xmlns="{ooxml}package/2006/relationships"><Relationship Id="r1" '
        f'Type="{ooxml}officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>',
        "word/styles.xml": styles,
        "word/document.xml": f'<w:document {_W}><w:body>{"".join(body)}<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar '
        'w:top="1000" w:right="1080" w:bottom="1000" w:left="1080" w:header="0" w:footer="0" w:gutter="0"/></w:sectPr>'
        '</w:body></w:document>'}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in files.items():
            zf.writestr(name, head + text)
    return out.getvalue()
