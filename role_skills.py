"""What employers usually ask for in a role, so that the resume pages can be specific: Python Developer, Nurse, ...

The list is a starting point. Skills from the live jobs with the same role name are added to it.
"""
import re

import data
import job_alerts
import matching

_ROLES = {
    "python developer": "Python, Django, Flask, FastAPI, SQL, REST APIs, Git, Unit testing, Docker, AWS",
    "java developer": "Java, Spring Boot, Hibernate, SQL, REST APIs, Maven, JUnit, Git, Microservices, Docker",
    "javascript developer": "JavaScript, TypeScript, React, Node.js, HTML, CSS, REST APIs, Git, Unit testing",
    "frontend developer": "JavaScript, TypeScript, React, HTML, CSS, Accessibility, Responsive design, Git, Unit testing",
    "backend developer": "APIs, SQL, Python, Java, Node.js, Docker, Git, Unit testing, Cloud, Security",
    "full stack developer": "JavaScript, React, Node.js, Python, SQL, REST APIs, HTML, CSS, Git, Docker",
    "web developer": "HTML, CSS, JavaScript, PHP, WordPress, SQL, Git, Responsive design, Accessibility",
    "mobile developer": "Kotlin, Swift, Flutter, React Native, REST APIs, Git, App Store, Unit testing",
    "software developer": "Git, SQL, REST APIs, Unit testing, Code review, Agile, Docker, Cloud, Debugging",
    "devops engineer": "Linux, Docker, Kubernetes, Terraform, AWS, Azure, CI/CD, Python, Monitoring, Git",
    "cloud engineer": "AWS, Azure, Terraform, Linux, Docker, Kubernetes, Networking, Security, Python",
    "data engineer": "Python, SQL, Spark, Airflow, ETL, Data warehouse, AWS, Azure, Data modelling, Git",
    "data scientist": "Python, SQL, Statistics, Machine learning, Pandas, scikit-learn, Data visualisation, Experiments",
    "data analyst": "SQL, Excel, Power BI, Tableau, Python, Data cleaning, Dashboards, Statistics, Reporting",
    "machine learning engineer": "Python, PyTorch, TensorFlow, SQL, Docker, MLOps, Data pipelines, Statistics, AWS, Git",
    "business analyst": "Requirements gathering, Stakeholder management, Process mapping, SQL, Excel, Agile, User stories, UAT",
    "cyber security analyst": "SIEM, Incident response, Vulnerability management, Networking, Risk assessment, Firewalls, ISO 27001",
    "qa tester": "Test cases, Regression testing, Selenium, API testing, Postman, SQL, Jira, Agile, Automation",
    "it support": "Windows, Active Directory, Microsoft 365, Networking, Ticketing, Troubleshooting, Customer service",
    "project manager": "Scheduling, Budgeting, Risk management, Stakeholder management, Agile, Reporting, Leadership, MS Project",
    "ux designer": "User research, Wireframing, Prototyping, Figma, Usability testing, Accessibility, Design systems",
    "graphic designer": "Photoshop, Illustrator, InDesign, Branding, Typography, Layout, Print, Figma",
    "marketing specialist": "SEO, Content, Social media, Google Analytics, Email marketing, Campaigns, Copywriting, Canva",
    "sales representative": "CRM, Prospecting, Negotiation, Cold calling, Account management, Targets, Presentations",
    "accountant": "Reconciliations, BAS, Tax, Xero, MYOB, Excel, Financial reporting, Month end, Payroll",
    "nurse": "AHPRA registration, Patient care, Medication administration, Clinical assessment, Infection control, Care plans, BLS",
    "aged care worker": "Certificate III, Personal care, Manual handling, First aid, Medication assistance, Dementia care, NDIS",
    "teacher": "Lesson planning, Classroom management, Assessment, Differentiation, Curriculum, Working with Children Check",
    "electrician": "Electrical licence, Fault finding, Installations, Testing and tagging, Wiring rules, White Card, Safety",
    "chef": "Food safety, Menu planning, Stock control, Kitchen management, Food preparation, Rostering, Costing",
    "warehouse worker": "Forklift licence, Picking and packing, Inventory, RF scanning, Manual handling, WHS, Dispatch",
    "retail assistant": "Customer service, POS, Cash handling, Stock replenishment, Merchandising, Sales, Teamwork",
    "receptionist": "Phone enquiries, Appointment scheduling, Microsoft Office, Customer service, Data entry, Filing",
    "administrator": "Microsoft Office, Data entry, Scheduling, Record keeping, Customer service, Invoicing, Email",
    "human resources": "Recruitment, Onboarding, Employee relations, Payroll, Policies, HRIS, Performance management",
}
_ROLES = {role: [s.strip() for s in skills.split(",")] for role, skills in _ROLES.items()}
MAX_SKILLS = 14


def for_role(role):
    """Skills asked for in this role, or [] when we know nothing about it. We never guess."""
    role = re.sub(r"\b(front|back)[ -]end\b", r"\1end", (role or "").lower()).replace("full-stack", "full stack")
    wanted = matching._title_tokens(role)
    if wanted == {"engineer"} and "engineer" not in role:       # just "Developer" or "Programmer"
        role, wanted = "software developer", {"software", "engineer"}
    if not wanted or wanted == {"engineer"}:                    # "Engineer" alone can be anything
        return []
    known = [r for r in _ROLES if matching._title_tokens(r) <= wanted]
    best = max(known, key=lambda r: (len(matching._title_tokens(r)), r != "software developer"), default=None)
    skills = list(_ROLES.get(best, []))
    for job in data.live_jobs():
        if job_alerts.title_matches(role, job["title"]):
            skills += job["tags"]
    out = []
    for skill in skills:
        if not any(mentions(known_skill, skill) for known_skill in out):
            out.append(skill)
    return out[:MAX_SKILLS]


def mentions(text, skill):
    """Is the skill written in the text as words of its own? "Java" is not in "JavaScript"; "REST API" is "REST APIs"."""
    if re.search(r"[a-z]{2}s$|[A-Z]s$", skill) and not skill.endswith("ss"):    # "Dashboards", "REST APIs"; not "CSS", "AWS"
        skill = skill[:-1]
    clean = lambda s: re.sub(r"[^a-z0-9+#]+", " ", re.sub(r"\.(?=\w)", "", s.lower())).strip()  # noqa: E731
    return bool(clean(skill) and re.search(rf"(?<![a-z0-9+#]){re.escape(clean(skill))}s?(?![a-z0-9+#])", clean(text)))


def compare(role, text):
    """(skills of the role that the text mentions, skills it does not mention)"""
    skills = for_role(role)
    return [s for s in skills if mentions(text, s)], [s for s in skills if not mentions(text, s)]


def for_profile(role, profile):
    """Everything the resume page shows about a role, only from what the person wrote in their profile."""
    parts = [*profile["skills"]]
    for e in profile["experience"]:
        parts += [e.get("title", ""), e.get("description", "")]
    parts += [e.get("qualification", "") for e in profile["education"]]
    have, missing = compare(role, " | ".join(parts))
    key = [s for s in profile["skills"] if any(mentions(s, h) or mentions(h, s) for h in have)]
    return {"role": role, "have": have, "missing": missing, "key_skills": key,
            "other_skills": [s for s in profile["skills"] if s not in key], "starter": _starter(role, profile, key)}


def _starter(role, profile, key_skills):
    """A first summary made of facts from the profile. The person edits it."""
    out = []
    jobs = [e for e in profile["experience"] if e.get("title") and e.get("company")]
    if role and jobs:
        out.append(f"{role} with experience as {jobs[0]['title']} at {jobs[0]['company']}.")
    elif role:
        out.append(f"{role} looking for a first role." if profile["no_experience"] else f"{role}.")
    skills = (key_skills or profile["skills"])[:5]
    if skills:
        out.append("Skilled in " + (", ".join(skills[:-1]) + " and " if len(skills) > 1 else "") + skills[-1] + ".")
    study = [e for e in profile["education"] if e.get("qualification")]
    if study:
        out.append(f"{study[0]['qualification']}" + (f" from {study[0]['institution']}." if study[0].get("institution") else "."))
    return " ".join(out)[:600]
