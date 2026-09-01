"""Pulling livery links out of a saved forum page.

The app cannot fetch forums.x-plane.org at all, so this is the path that makes
those threads usable: the user's browser saves the page, and this reads it.
The fixture mirrors the shape of an Invision Community post - the software
x-plane.org runs - including the boilerplate links that must not be mistaken
for liveries.
"""

from __future__ import annotations

import unittest

from liverymanager.sources import forumthread

THREAD = """
<html><body>
<nav><a href="https://forums.x-plane.org/">Home</a>
     <a href="https://forums.x-plane.org/search/">Search</a></nav>

<div class="ipsComment">
  <a href="https://forums.x-plane.org/profile/12345-painter/">painter</a>
  <div class="cPost">
    Here is my Swiss HB-JHA for the A339:
    <a href="https://www.dropbox.com/s/abc123/Swiss%20HB-JHA.zip?dl=0">Swiss HB-JHA</a>
    <a href="#comment-1" data-action="quote">Quote</a>
    <a href="https://forums.x-plane.org/topic/318522/?do=reportComment">Report</a>
  </div>
</div>

<div class="ipsComment">
  <div class="cPost">
    Lufthansa D-AIMA:
    <a href="https://drive.google.com/file/d/1AbCdEfGh/view?usp=sharing">Lufthansa D-AIMA (8K)</a>
    and the paint kit <a href="https://forums.x-plane.org/files/file/900-a330-paint-kit/">paint kit</a>
  </div>
</div>

<div class="ipsComment">
  <div class="cPost">
    <a href="https://www.mediafire.com/file/xyz/Delta_N401DX.rar/file">Delta N401DX</a>
    <a href="https://mega.nz/file/abcdef#key">Air Canada C-GHKR</a>
    <a href="https://painterspage.example.com/liveries/qantas-vh-qpa.zip">https://painterspage.example.com/liveries/qantas-vh-qpa.zip</a>
  </div>
</div>

<footer><a href="https://forums.x-plane.org/privacy/">Privacy Policy</a>
        <a href="https://forums.x-plane.org/terms/">Terms of Use</a></footer>
</body></html>
"""


class ThreadParsingTests(unittest.TestCase):
    def setUp(self):
        self.links = forumthread.parse_thread(THREAD)
        self.by_title = {lst.title: lst for lst in self.links}

    def test_finds_every_livery_link(self):
        self.assertEqual(len(self.links), 5)

    def test_keeps_the_link_text_as_the_name(self):
        self.assertIn("Swiss HB-JHA", self.by_title)
        self.assertIn("Lufthansa D-AIMA (8K)", self.by_title)

    def test_ignores_forum_boilerplate(self):
        titles = " ".join(self.by_title)
        for noise in ("Quote", "Report", "Privacy", "Terms", "Home", "Search"):
            self.assertNotIn(noise, titles)

    def test_ignores_the_paint_kit_link(self):
        """A paint kit is for painters, not something to install."""
        self.assertFalse(any("paint" in t.lower() for t in self.by_title))

    def test_a_bare_url_falls_back_to_the_file_name(self):
        self.assertIn("qantas vh qpa", self.by_title)

    def test_marks_hosts_that_only_serve_browsers(self):
        mega = next(lst for lst in self.links if "mega.nz" in lst.url)
        self.assertTrue(forumthread.is_browser_only(mega.url))
        dropbox = next(lst for lst in self.links if "dropbox" in lst.url)
        self.assertFalse(forumthread.is_browser_only(dropbox.url))

    def test_the_same_link_twice_is_listed_once(self):
        doubled = THREAD + THREAD
        self.assertEqual(len(forumthread.parse_thread(doubled)), 5)

    def test_relative_links_resolve_against_the_page(self):
        links = forumthread.parse_thread(
            '<a href="/uploads/monthly/swiss.zip">Swiss</a>',
            page_url="https://forums.x-plane.org/topic/318522-toliss/",
        )
        self.assertEqual(links[0].url, "https://forums.x-plane.org/uploads/monthly/swiss.zip")

    def test_the_thread_subject_carries_the_aircraft(self):
        """Link text never names the airframe; the thread heading does."""
        page = ("<title>ToLiss A330-900 Addon Liveries, Paintkit - X-Plane.Org Forum</title>"
                + THREAD)
        self.assertEqual(
            forumthread.thread_subject(page),
            "ToLiss A330-900 Addon Liveries, Paintkit",
        )

    def test_a_heading_wins_over_the_document_title(self):
        page = "<title>Site name</title><h1>ToLiss A321 liveries</h1>"
        self.assertEqual(forumthread.thread_subject(page), "ToLiss A321 liveries")

    def test_a_page_with_no_subject_is_not_fatal(self):
        self.assertEqual(forumthread.thread_subject("<p>nothing</p>"), "")

    def test_a_page_with_no_downloads_yields_nothing(self):
        self.assertEqual(forumthread.parse_thread("<a href='/topic/1/'>a topic</a>"), [])


if __name__ == "__main__":
    unittest.main()
