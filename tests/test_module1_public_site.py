"""Module 1, the public website: place search, search engine descriptions, year, labels and honest texts."""
import json
import re
import unittest
from datetime import datetime
from unittest import mock

import app
import au_time
import job_alerts
from tests import conftest

PUBLIC = ("/", "/jobs", "/companies", "/salary-guide", "/career-resources", "/contact", "/privacy", "/terms", "/refund-policy")


class PlaceSearchTests(unittest.TestCase):
    def test_both_names_of_a_state_find_the_same_jobs(self):
        for place in ("Sydney, NSW", "Sydney, NSW, Australia", "Sydney, New South Wales, Australia"):
            for wanted in ("", "syd", "Sydney", "NSW", "nsw", "New South Wales", "new south", "Australia",
                           "Sydney, New South Wales, Australia", "New South Wales, Australia"):
                self.assertTrue(job_alerts.place_matches(wanted, place), f"{wanted!r} in {place!r}")
            for wanted in ("Victoria", "VIC", "Western Australia", "WA", "Melbourne", "Mars", "ydney"):
                self.assertFalse(job_alerts.place_matches(wanted, place), f"{wanted!r} in {place!r}")

    def test_short_state_names_are_whole_words(self):
        self.assertFalse(job_alerts.place_matches("WA", "Wagga Wagga, NSW"))
        self.assertFalse(job_alerts.place_matches("SA", "Salisbury, QLD"))
        self.assertTrue(job_alerts.place_matches("WA", "Perth, WA"))

    def test_other_countries_and_remote(self):
        self.assertFalse(job_alerts.place_matches("Australia", "Hyderabad, Telangana, India"))
        self.assertTrue(job_alerts.place_matches("India", "Hyderabad, Telangana, India"))
        self.assertTrue(job_alerts.place_matches("Remote", "Perth, WA", "Remote"))

    def test_a_job_alert_for_a_state_finds_its_jobs(self):
        job = {"title": "Nurse", "location": "Sydney, NSW", "mode": "On-site", "industry": "Healthcare",
               "type": "Full-time", "experience": "Entry level", "salary_max": 90000}
        self.assertTrue(job_alerts.matches({"location": "New South Wales, Australia"}, job))
        self.assertFalse(job_alerts.matches({"location": "Queensland, Australia"}, job))


class PublicPageTests(unittest.TestCase):
    def setUp(self):
        app.app.config["TESTING"] = True
        self.c = app.app.test_client()

    def text(self, url):
        res = self.c.get(url)
        self.assertEqual(res.status_code, 200, url)
        return res.get_data(as_text=True)

    def test_every_public_page_has_its_own_description(self):
        with mock.patch.dict("os.environ", {"PUBLIC_BASE_URL": "https://site.test/"}):
            job = next(iter(re.findall(r"/jobs/\d+", self.text("/sitemap.xml"))), None)
            seen = set()
            for url in PUBLIC + ((job,) if job else ()):
                html = self.text(url + "?q=x")
                found = re.findall(r'<meta name="description" content="([^"]{30,220})">', html)
                self.assertEqual(len(found), 1, url)
                seen.add(found[0])
                if url == job:                      # the advert's own words, not only its title and place
                    self.assertGreater(len(found[0].split(". ", 2)[-1]), 20, found[0])
                self.assertIn(f'<link rel="canonical" href="https://site.test{url}">', html)
                self.assertIn('property="og:image" content="https://site.test/static/images/jobflex-logo.png"', html)
        self.assertEqual(len(seen), len(PUBLIC) + bool(job))

    def test_private_pages_never_give_their_address(self):
        for url in (f"/{app.ADMIN_PATH}/login", "/seeker/login", "/employer/login"):
            html = self.c.get(url).get_data(as_text=True)
            self.assertNotIn("canonical", html, url)
            self.assertNotIn("og:url", html, url)

    def test_the_year_is_this_year(self):
        class Later(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2031, 5, 1, tzinfo=tz or au_time.ZONE)
        with mock.patch.object(app, "datetime", Later):
            self.assertIn("© 2031", self.text("/contact"))

    def test_home_search_boxes_have_names(self):
        html = self.text("/")
        self.assertIn('aria-label="Job title, skill or company"', html)
        self.assertIn('aria-label="Location"', html)
        self.assertNotIn(">1 roles<", html)

    def test_the_jobs_page_knows_both_names_of_a_state(self):
        def found(place):
            return json.loads(re.search(r'"first": (\{.*\}),', self.text(f"/jobs?location={place}"))[1])["total"]
        self.assertEqual(found("NSW"), found("New+South+Wales"))
        self.assertGreater(found("NSW"), 0)


assert conftest                                                       # cuts every connection to real services
