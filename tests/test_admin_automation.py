"""Automation (admin_auto.py): what it does by itself, and above all what it must never do."""
from datetime import datetime, timedelta, timezone

import pytest

import admin_auth
import admin_auto
import admin_desk
import app as app_module
import auth_common
import inbox
import job_alerts
import job_store
import settings_store
from tests.control_helpers import admin, seeker  # noqa: F401
from tests.test_admin_console import TEXT, ad, ago
from tests.test_module13_admin import edit, news
from tests.test_module9_applicants import client, w  # noqa: F401

FEE = TEXT + "Pay the registration fee before the first shift."
PHONE = TEXT + "Call 0412 345 678."


class Auto:
    def __init__(self, db):
        self.db, self.log, self.mails = db, [], []

    def on(self, *rules):
        """Only these rules, switched on an hour ago."""
        settings_store.set("automation", {"paused": False, "rules": {k: ago(hours=1) if k in rules else None for k in admin_auto.RULES}})

    def run(self):
        job_store.refresh()
        admin_auto.run()
        job_store.refresh()

    def status(self, number):
        job_store.refresh()
        return job_store.get_job(number)["status"]

    def did(self, what):
        return [d for action, d in self.log if action == what]

    def news(self, words):
        return [n for n in self.db.rows["notifications"] if words in n["title"] + n["body"]]


@pytest.fixture
def auto(monkeypatch, fake_db):
    out = Auto(fake_db)
    for table in ("jobs", "admin_reports", "notifications"):
        fake_db.rows[table][:] = [r for r in fake_db.rows[table] if r.get("is_demo")]
    fake_db.rows["app_settings"][:] = [r for r in fake_db.rows["app_settings"] if not r["key"].startswith(("auto", "job-checked"))]
    monkeypatch.setattr(admin_auth, "audit", lambda event, **kw: out.log.append((event, kw)))
    monkeypatch.setattr(admin_auth, "list_audit", lambda **kw: [
        {"action": a, "ts": datetime.now(timezone.utc).timestamp(), "details": d} for a, d in out.log])
    monkeypatch.setattr(admin_auth, "list_admins", lambda: [
        {"role": "super_admin", "status": "active", "email": "boss@jobflex.test"},
        {"role": "admin", "status": "active", "email": "guest@jobflex.test"},
        {"role": "super_admin", "status": "disabled", "email": "old@jobflex.test"}])
    monkeypatch.setattr(auth_common, "email_with_retry", lambda to, subject, body, *a: out.mails.append((to, subject, body)))
    with app_module.app.app_context():
        yield out
    job_store.refresh()


# ----------------------------------------------------------- word checks --
@pytest.mark.parametrize("text,expected", [
    ("A registration fee of $50 is needed.", True), ("Pay the training fee first", True), ("A deposit is required.", True),
    ("Send us gift cards to start.", True), ("The fee will be refunded. Pay the application fee today.", True),
    ("There is no training fee.", False), ("We never ask for a registration fee.", False), ("You don't pay a joining fee.", False),
    ("Gift cards for your birthday.", False), ("We need your bank details to pay you.", False), ("We cover the application fee.", False)])
def test_money_words(text, expected):
    assert admin_auto.asks_for_money(text) is expected


@pytest.mark.parametrize("text,expected", [
    ("Call 0412 345 678", True), ("Call +61 412 345 678", True), ("Call (02) 9999 1234", True), ("Write to a@b.example", True),
    ("Start 04 12 2026 08:00", False), ("ABN 51 824 753 556", False), ("Salary 60000 to 70000, 38 hours", False), ("Job 0400", False)])
def test_contact_words(text, expected):
    assert admin_auto.has_contact(text) is expected


# -------------------------------------------------------------- switches --
def test_rules_that_employers_notice_are_off_at_first(auto):
    bad = [ad(about_role=FEE), ad(about_role=PHONE)]
    auto.run()
    assert [auto.status(n) for n in bad] == ["Approved"] * 2 and not set(admin_auto.config()["on"]) & set(admin_auto.OFFLINE)


def test_paused_means_nothing_happens(auto):
    auto.on("money", "fix")
    admin_auto.switch("all", False)
    number = ad(about_role=FEE)
    auto.run()
    assert auto.status(number) == "Approved" and not auto.log
    admin_auto.switch("all", True)
    auto.run()
    assert auto.status(number) == "Review"


def test_unreadable_settings_stop_everything(auto, monkeypatch):
    auto.on("money")
    number = ad(about_role=FEE)

    def broken(_key):
        raise ConnectionError("down")
    monkeypatch.setattr(admin_auto, "_read", broken)
    with pytest.raises(ConnectionError):
        admin_auto.run()
    assert auto.status(number) == "Approved"


def test_a_broken_automation_never_stops_the_job_alerts(auto, monkeypatch):
    def broken():
        raise ValueError
    sent = []
    monkeypatch.setattr(admin_auto, "run", broken)
    monkeypatch.setattr(job_alerts, "run_due", lambda: sent.append(1))
    job_alerts.check_then_send()
    assert sent == [1]


def test_one_broken_rule_does_not_stop_the_others_and_is_shown(auto, monkeypatch):
    auto.on("money", "fix")
    monkeypatch.setitem(admin_auto.WORK, "money", lambda run: 1 / 0)
    number = ad(about_role=PHONE)
    auto.run()
    assert auto.status(number) == "Rejected" and admin_auto.page()["failed"] == [admin_auto.RULES["money"][1]]


def test_switching_a_rule_on_leaves_older_ads_alone(auto):
    number = ad(about_role=FEE)
    next(r for r in auto.db.rows["jobs"] if r["id"] == number)["updated_at"] = ago(hours=5)
    auto.on("money")
    auto.run()
    assert auto.status(number) == "Approved"


# ------------------------------------------------------ taking ads offline --
def test_an_ad_that_asks_for_money_waits_for_the_admin(auto):
    auto.on("money")
    bad, good = ad(about_role=FEE), ad(title="Good one")
    auto.run()
    auto.run()
    assert auto.status(bad) == "Review" and auto.status(good) == "Approved"
    assert len(auto.did("auto:stopped")) == 1 and len(auto.news("being reviewed")) == 1
    assert [m[0] for m in auto.mails] == ["boss@jobflex.test"] and app_module.ADMIN_PATH not in auto.mails[0][2]
    assert "money" in admin_auto.notes([job_store.get_job(bad)])[bad]


def test_the_admin_has_the_last_word(auto):
    auto.on("money", "fix", "reported")
    number = ad(about_role=FEE + PHONE)
    auto.run()
    assert admin_desk.moderate(job_store.get_job(number), "approve")[0] == "Approved"
    auto.run()
    assert auto.status(number) == "Approved"


def test_a_text_the_admin_has_read_is_not_stopped(auto):
    auto.on("money")
    number = ad(about_role=FEE)
    admin_desk.mark_checked(job_store.get_job(number))
    auto.run()
    assert auto.status(number) == "Approved"


def test_paid_days_stand_still_while_the_ad_waits(auto):
    auto.on("money")
    number = ad(about_role=FEE)
    auto.run()
    end = job_store._parse_ts(job_store.get_job(number)["live_until"])
    job_store.update_job(number, rejected_at=ago(hours=30))
    admin_desk.moderate(job_store.get_job(number), "approve")
    gained = job_store._parse_ts(job_store.get_job(number)["live_until"]) - end
    assert timedelta(hours=29) < gained < timedelta(hours=31)


def test_an_ad_that_changed_in_the_meantime_is_left_alone(auto):
    number = ad(about_role=FEE)
    next(r for r in auto.db.rows["jobs"] if r["id"] == number)["updated_at"] = ago(minutes=5)
    job_store.refresh()
    seen = job_store.get_job(number)
    job_store.update_job(number, about_role=TEXT)
    assert job_store.decide_unchanged(seen, "Review") is False and auto.status(number) == "Approved"


def test_a_failed_change_is_tried_again(auto, monkeypatch):
    auto.on("fix")
    number, real = ad(about_role=PHONE), job_store.decide_unchanged
    monkeypatch.setattr(job_store, "decide_unchanged", lambda *a: False)
    auto.run()
    assert auto.status(number) == "Approved" and not auto.news("not approved")
    assert not [r for r in auto.db.rows["app_settings"] if r["key"].startswith("auto-")]
    monkeypatch.setattr(job_store, "decide_unchanged", real)
    auto.run()
    assert auto.status(number) == "Rejected"


def test_it_stops_at_most_ten_ads_a_day_and_says_so_once(auto):
    auto.on("money", "fix")
    numbers = [ad(title=f"Bad {i}", about_role=FEE if i % 2 else PHONE) for i in range(14)]
    for _ in range(3):
        auto.run()
    assert sum(auto.status(n) != "Approved" for n in numbers) == admin_auto.MAX_STOPS
    assert len([m for m in auto.mails if "many" in m[1]]) == 1 and admin_auto.page()["limit"]


# --------------------------------------------------------------- reports --
def report(number, people):
    for p in people:
        assert job_store.add_report(job_store.get_job(number), p, "They asked for money at the interview.")


def people(db, count, **age):
    out = [seeker(f"r{i}-{age}@example.test") for i in range(count)]
    for row in db.rows["seekers"]:
        if row["id"] in out:
            row["created_at"] = ago(**age)
    return out


def test_three_people_stop_an_ad_and_new_accounts_do_not_count(auto):
    auto.on("reported")
    two, fresh, three = ad(title="Two"), ad(title="Fresh"), ad(title="Three")
    old, new = people(auto.db, 3, days=9), people(auto.db, 3, hours=2)
    report(two, old[:2] + new[:1])
    report(fresh, new)
    report(three, old)
    auto.run()
    assert [auto.status(n) for n in (two, fresh, three)] == ["Approved", "Approved", "Review"]
    admin_desk.moderate(job_store.get_job(three), "approve")
    auto.run()
    assert auto.status(three) == "Approved"                         # the same three reports do not count twice


def test_answered_reports_are_closed_and_others_stay(auto):
    auto.on("reports", "fix")
    rejected, online, machine = ad(title="A"), ad(title="B"), ad(title="C", about_role=PHONE)
    who = people(auto.db, 1, days=9)
    for number in (rejected, online, machine):
        report(number, who)
    admin_desk.moderate(job_store.get_job(rejected), "reject")
    auto.run()
    assert auto.status(machine) == "Rejected"
    assert {r["job_id"]: r["status"] for r in auto.db.rows["admin_reports"]} == {rejected: "Resolved", online: "Open", machine: "Open"}


# ------------------------------------------------------ correct and return --
def correct(number, text):
    """What the employer's edit does with a rejected ad that has paid time left (job_store.save_edit)."""
    job_store.update_job(number, status="Pending", about_role=text)


def test_a_corrected_ad_goes_online_by_itself(auto):
    auto.on("fix")
    number = ad(about_role=PHONE)
    auto.run()
    assert auto.status(number) == "Rejected" and auto.news("Remove it and send the ad again")
    correct(number, TEXT)
    auto.run()
    assert auto.status(number) == "Approved" and auto.did("auto:online") and auto.news("Your job is online")
    assert number in [j["id"] for j in admin_desk.queue("new")]      # the admin still sees it


@pytest.mark.parametrize("text", [PHONE, FEE, TEXT + "Young female only.", TEXT + "See https://example.test"])
def test_a_correction_that_is_not_fine_stays_offline(auto, text):
    auto.on("fix", "money")
    number = ad(about_role=PHONE)
    auto.run()
    correct(number, text)
    auto.run()
    assert auto.status(number) == "Pending"


def test_after_three_tries_the_admin_reads_it(auto):
    auto.on("fix")
    number = ad(about_role=PHONE)
    for i in range(6):
        auto.run()
        if auto.status(number) == "Rejected":
            correct(number, PHONE + " Please" * (i + 1))
    assert len(auto.did("auto:stopped")) == admin_auto.MAX_TRIES and auto.status(number) == "Pending"


@pytest.mark.parametrize("action", ["reject", "suspend", "review"])
def test_after_an_admin_decided_automation_never_puts_it_online(auto, action):
    auto.on("fix")
    number = ad(about_role=PHONE)
    auto.run()
    admin_desk.moderate(job_store.get_job(number), action)
    correct(number, TEXT)
    auto.run()
    assert auto.status(number) == "Pending"


def test_an_ad_rejected_by_an_admin_never_returns_by_itself(auto):
    auto.on("fix")
    number = ad(about_role=TEXT)
    admin_desk.moderate(job_store.get_job(number), "reject")
    correct(number, TEXT + "Better.")
    auto.run()
    assert auto.status(number) == "Pending"


def test_automation_gives_no_free_days(auto):
    auto.on("fix")
    number = ad(about_role=PHONE)
    auto.run()
    correct(number, TEXT)
    job_store.update_job(number, live_until=ago(days=9))
    auto.run()
    assert auto.status(number) == "Pending"


# -------------------------------------------------------------- safe ads --
def known_employer(employer=77):
    return [ad(title=f"Old {i}", employer_id=employer, published_at=ago(days=40), live_from=ago(days=40)) for i in range(3)]


def waits(number):
    job_store.refresh()
    return number in [j["id"] for j in admin_desk.queue("new")]


def test_a_known_good_employer_needs_no_check(auto):
    auto.on("check")
    known_employer()
    safe, flagged = ad(title="New", employer_id=77), ad(title="Flagged", employer_id=77, about_role=TEXT + "Young female only.")
    auto.run()
    assert not waits(safe) and waits(flagged) and [d["job_id"] for d in auto.did("auto:checked")] == [safe]
    job_store.update_job(safe, about_role=TEXT + "Something new.")
    assert waits(safe)


def test_an_unknown_employer_is_always_read(auto):
    auto.on("check")
    numbers = [ad(title=f"Many {i}", employer_id=78) for i in range(5)]
    auto.run()
    assert all(map(waits, numbers))                                 # their own new ads prove nothing
    for number in numbers[:3]:
        admin_desk.mark_checked(job_store.get_job(number))
    auto.run()
    assert not any(map(waits, numbers))


@pytest.mark.parametrize("why", ["rejected", "suspended", "reported", "stopped"])
def test_an_employer_with_a_bad_ad_is_read_again(auto, why):
    auto.on("check")
    old = known_employer()
    if why == "reported":
        report(old[0], people(auto.db, 1, days=9))
    elif why == "stopped":
        settings_store.set(f"auto-stopped:{old[0]}:abc", {"rule": "fix", "at": ago(days=3)})
    else:
        job_store.update_job(old[0], status=why.title())
    number = ad(title="New", employer_id=77)
    auto.run()
    assert waits(number)


# --------------------------------------------------------------- morning --
def test_the_morning_email_comes_once_and_only_with_news(auto, monkeypatch):
    auto.on("email")
    monkeypatch.setattr(admin_auto, "_now", lambda: datetime(2027, 1, 11, 19, 0, tzinfo=timezone.utc))      # 6 am in Sydney
    monkeypatch.setattr(admin_auto.services, "due", list)
    monkeypatch.setattr(admin_desk, "waiting", lambda can: [])
    auto.run()
    monkeypatch.setattr(admin_auto, "_now", lambda: datetime(2027, 1, 11, 21, 0, tzinfo=timezone.utc))      # 8 am
    auto.run()
    assert not auto.mails
    monkeypatch.setattr(admin_desk, "waiting", lambda can: [{"count": 2, "text": "refund requests", "failed": False},
                                                            {"count": 0, "text": "reports from job seekers", "failed": False}])
    for _ in range(3):
        auto.run()
    assert [m[0] for m in auto.mails] == ["boss@jobflex.test"]
    text = auto.mails[0][2]
    assert "2 refund requests" in text and "reports" not in text and app_module.ADMIN_PATH not in text


# -------------------------------------------------------------- the page --
def test_a_phone_number_in_the_title_counts(auto):
    auto.on("fix")
    number = ad(title="Baker 0412 345 678")
    auto.run()
    assert auto.status(number) == "Rejected"


def test_the_switches_work_without_the_audit_log(admin, auto, monkeypatch):  # noqa: F811
    def broken(**_kw):
        raise ConnectionError
    monkeypatch.setattr(admin_auth, "list_audit", broken)
    assert "could not be read" in admin.page("/automation")


def test_the_page_switches_rules(admin, auto):  # noqa: F811
    html = admin.page("/automation")
    assert "It has not run yet" in html and html.count('role="switch"') == len(admin_auto.RULES)
    assert "off" not in admin.post("/automation", {"rule": "money", "on": True})["message"]
    assert "money" in admin_auto.config()["on"] and "Automation is working" in admin.page("/automation")
    admin.post("/automation", {"rule": "money", "on": False})
    assert "money" not in admin_auto.config()["on"]
    admin.post("/automation", {"rule": "all", "on": False})
    assert "Everything is paused" in admin.page("/automation")


@pytest.mark.parametrize("body", [{}, {"rule": "money"}, {"rule": "money", "on": "yes"}, {"rule": "delete", "on": True},
                                  {"rule": ["money"], "on": True}, {"rule": "paused", "on": True}])
def test_wrong_switches_are_refused(admin, auto, body):  # noqa: F811
    admin.post("/automation", body, 400)


def test_the_reason_is_shown_where_the_admin_decides(admin, auto):  # noqa: F811
    auto.on("money")
    number = ad(about_role=FEE)
    auto.run()
    assert "Automation took it offline" in admin.page("/check-jobs?show=waiting")
    assert auto.status(number) == "Review" and inbox.JOB_NEWS["Review"]


def test_before_the_settings_table_exists_nothing_breaks(admin, auto):  # noqa: F811
    number = ad()
    auto.db.missing_tables.add("app_settings")
    try:
        admin_auto.run()
        assert admin_desk.moderate(job_store.get_job(number), "reject")[0] == "Rejected"
        admin.page("/check-jobs?show=stopped")
    finally:
        auto.db.missing_tables.discard("app_settings")


def test_what_an_admin_writes_is_left_alone(admin, auto):  # noqa: F811
    from tests.test_control_records import GOOD
    auto.on("fix")
    text = {**GOOD, "about_role": PHONE, "status": "Approved"}
    number = admin.post("/jobs", text)["id"]
    auto.run()
    assert auto.status(number) == "Approved"
    admin.post(f"/jobs/{number}", {**text, "about_role": PHONE + " Ask for Kim."})
    auto.run()
    assert auto.status(number) == "Approved" and not waits(number)


# --------------------------------------------- with the employer's own form --
def test_the_employer_corrects_the_ad_and_it_returns_at_once(w, admin, monkeypatch):  # noqa: F811
    """Through the real pages: a phone number is added to an ad that is online, then removed again."""
    w.row("jobs", id=w.job_a)["live_until"] = ago(days=-20)
    job_store.refresh()
    admin.post("/automation", {"rule": "fix", "on": True})
    c = client("employer", w.a)

    def state():
        job_store.refresh()
        return job_store.get_job(w.job_a)["status"], client().get(f"/jobs/{w.job_a}").status_code
    assert edit(w, c, w.job_a, description="Feed the zebras. " * 5 + "Call 0412 345 678.").status_code == 200
    assert state() == ("Rejected", 404)
    assert edit(w, c, w.job_a).status_code == 200
    assert state() == ("Approved", 200)
    assert len([n for n in news(w, employer_id=w.a, kind="job")]) == 2
