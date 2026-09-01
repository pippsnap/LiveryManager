"""The download catalogue: parsing listings, storing them, and matching them.

No test here touches the network. The x-plane.to markup is pinned as a
fixture, so a parser change is caught here rather than against a live site.
"""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from liverymanager.catalogue import Catalogue
from liverymanager.sources import Listing, xplaneto
from liverymanager.staging import rank_aircraft

from .support import InstallTestCase

#: One card, trimmed from a real /liveries page on 2026-09-01.
CARD = """
<div class="bg-white rounded-lg shadow-sm overflow-hidden hover:shadow-xl">
<div class="relative">
<a href="/file/2479/icelandair-liveries-for-q4xp">
<img class="w-full h-48 object-cover" height="500"
 src="https://cdn.x-plane.to/images/01/icelandair-liveries-for-q4xp-fjhwO.jpg?width=600" width="600"/>
</a>
</div>
<div class="p-4">
<span class="inline-block bg-gray-800 text-white px-2 py-1 rounded-md text-xs mb-2"><i
 class="mr-1 fa fa-paint-brush" aria-hidden="true"></i> FlyJSim Q4XP</span>
<h3 class="font-bold text-lg">
<a href="/file/2479/icelandair-liveries-for-q4xp" class="text-dark">
Icelandair liveries for Q4XP                </a>
</h3>
<p class="text-gray-600 text-sm text-justify">
This add-on features Icelandair liveries for the FlyJSim Q4XP aircraft...            </p>
<div class="flex items-center mt-2">
<div class="ml-auto flex items-center">
<span class="text-gray-600 text-sm">12</span>
</div>
</div>
<div class="flex justify-between items-center mt-2 text-sm text-gray-500">
<span>by arcticpilot</span>
<span>1.0 &bull; 147.67 MB</span>
</div>
</div>
</div>
""".replace("&bull;", "•")


class ParserTests(unittest.TestCase):
    def test_parses_every_field_from_a_card(self):
        (listing,) = xplaneto.parse_listings(CARD)
        self.assertEqual(listing.ref, "2479")
        self.assertEqual(listing.title, "Icelandair liveries for Q4XP")
        self.assertEqual(listing.aircraft_tag, "FlyJSim Q4XP")
        self.assertEqual(listing.author, "arcticpilot")
        self.assertEqual(listing.version, "1.0")
        self.assertEqual(listing.size_human, "147.67 MB")
        self.assertEqual(listing.downloads, 12)
        self.assertTrue(listing.url.startswith("https://x-plane.to/file/2479/"))
        self.assertIn("cdn.x-plane.to", listing.thumbnail)

    def test_survives_a_card_with_only_a_link(self):
        """A redesign should thin the catalogue, not break the app."""
        (listing,) = xplaneto.parse_listings(
            '<div class="bg-white rounded-lg shadow-sm overflow-hidden">'
            '<a href="/file/99/swiss-a220-livery"></a></div>'
        )
        self.assertEqual(listing.ref, "99")
        self.assertEqual(listing.title, "swiss a220 livery")
        self.assertEqual(listing.author, "")

    def test_ignores_markup_with_no_cards(self):
        self.assertEqual(xplaneto.parse_listings("<html><body>nothing</body></html>"), [])

    def test_a_card_is_counted_once_despite_repeated_links(self):
        doubled = CARD + CARD.replace("/file/2479/", "/file/2480/")
        self.assertEqual([lst.ref for lst in xplaneto.parse_listings(doubled)], ["2479", "2480"])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "catalogue.json"

    def tearDown(self):
        self._tmp.cleanup()

    def _listing(self, ref: str, title: str = "A Livery") -> Listing:
        return Listing(source="xplaneto", ref=ref, title=title, url=f"https://x-plane.to/file/{ref}/x",
                       indexed_at=time.time())

    def test_survives_a_restart(self):
        catalogue = Catalogue(self.path)
        catalogue.listings = {lst.id: lst for lst in [self._listing("1"), self._listing("2")]}
        catalogue.save()

        reloaded = Catalogue(self.path)
        self.assertEqual(len(reloaded.listings), 2)
        self.assertEqual({lst.ref for lst in reloaded.all()}, {"1", "2"})

    def test_a_corrupt_index_is_not_fatal(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("{not json", encoding="utf-8")
        self.assertEqual(Catalogue(self.path).listings, {})

    def test_new_listings_are_relative_to_the_last_look(self):
        catalogue = Catalogue(self.path)
        old = self._listing("1")
        old.indexed_at = time.time() - 100
        catalogue.listings[old.id] = old
        catalogue.mark_seen()

        fresh = self._listing("2")
        catalogue.listings[fresh.id] = fresh
        self.assertEqual([lst.ref for lst in catalogue.new_listings()], ["2"])

    def test_refresh_only_reports_what_was_not_already_indexed(self):
        catalogue = Catalogue(self.path)
        batch = [self._listing("1"), self._listing("2")]

        class FakeSource:
            name = "xplaneto"
            label = "Fake"
            indexable = True

            def pages(self, limit, seen=None, progress=None):
                return [lst for lst in batch if lst.ref not in (seen or set())]

        import liverymanager.catalogue as module

        original = module.SOURCES
        module.SOURCES = (FakeSource(),)
        try:
            self.assertEqual(len(catalogue.refresh()), 2)
            self.assertEqual(len(catalogue.refresh()), 0, "a second refresh adds nothing")
        finally:
            module.SOURCES = original


class ListingMatchingTests(InstallTestCase):
    """The half that makes the catalogue useful: is this for a plane I own?"""

    def setUp(self):
        super().setUp()
        self.library_data = self.library().get()

    def _best(self, text: str):
        ranked = rank_aircraft(text, self.library_data)
        return ranked[0]["aircraft_name"] if ranked else None

    def test_a_manufacturer_name_alone_does_not_match(self):
        """"China Airlines Boeing 787-9" must not match a 737 on "Boeing"."""
        self.assertIsNone(self._best("China Airlines Boeing 787-9 Magknight"))

    def test_a_type_number_matches(self):
        self.assertIn("A321", self._best("Lufthansa A321 for X-Plane 12"))

    def test_the_developer_name_matches(self):
        self.assertIn("A321", self._best("ToLiss repaint by someone"))

    def test_an_airline_name_alone_does_not_match(self):
        self.assertIsNone(self._best("Air France cargo international"))

    def test_owned_only_search_hides_aircraft_you_do_not_have(self):
        catalogue = Catalogue(Path(self._tmp.name) / "catalogue.json")
        for ref, title in (("1", "Swiss ToLiss A321"), ("2", "ANA Boeing 787-9 Dreamliner")):
            listing = Listing(source="xplaneto", ref=ref, title=title, url="https://x-plane.to/x",
                              indexed_at=time.time())
            catalogue.listings[listing.id] = listing

        owned = catalogue.search(library=self.library_data, owned_only=True)
        self.assertEqual([lst.title for lst in owned], ["Swiss ToLiss A321"])
        self.assertEqual(len(catalogue.search(library=self.library_data, owned_only=False)), 2)


class MatcherRegressionTests(InstallTestCase):
    """Cases the real catalogue produced that the matcher got wrong."""

    def setUp(self):
        super().setUp()
        self.library_data = self.library().get()

    def _best(self, text: str):
        ranked = rank_aircraft(text, self.library_data)
        return ranked[0]["aircraft_name"] if ranked else None

    def test_a_short_number_is_not_a_type(self):
        """"787-10" yields "10"; that must not match an ASK 21 or an RV-10."""
        self.assertIsNone(self._best("China Airlines Boeing 787-9 & 787-10 Magknight"))

    def test_a_different_type_from_the_same_developer_does_not_match(self):
        """The fixture has a ToLiss A321; an A320neo pack is not for it."""
        self.assertIsNone(self._best("Dart Airlines Livery for the ToLiss A320NEO"))

    def test_the_icon_file_names_the_airframe(self):
        """"ITA (EI-HJN)" names no aeroplane; A330-900_icon11.png does."""
        from liverymanager.staging import icon_hints

        pack = Path(self._tmp.name) / "pack"
        (pack / "ITA (EI-HJN)").mkdir(parents=True)
        for name in ("A330-900_icon11.png", "A330-900_StdDef_icon11.png",
                     "A330-900_XP11_icon11_thumb.png"):
            (pack / "ITA (EI-HJN)" / name).write_bytes(b"x")
        self.assertEqual(icon_hints(pack), "a330-900")

    def test_the_acf_stem_beats_a_similar_aircraft(self):
        """The real miss: an A330-900 pack matching a Laminar A330-300.

        The fixture's A321 add-on ships "a321.acf"; a pack whose icon names
        "a321" must land there rather than on a same-family neighbour.
        """
        ranked = rank_aircraft("ITA EI-HJN a321", self.library_data)
        self.assertIn("A321", ranked[0]["aircraft_name"])
        self.assertIn("a321", ranked[0]["matched"])

    def test_variant_qualifiers_are_stripped_from_acf_names(self):
        from liverymanager.staging import normalise_airframe

        for raw in ("A330-900_XP11_StdDef", "A330-900_StdDef", "A330-900_XP11", "A330-900"):
            self.assertEqual(normalise_airframe(raw), "a330-900")

    def test_the_matching_type_from_that_developer_still_matches(self):
        self.assertIn("A321", self._best("Dart Airlines Livery for the ToLiss A321"))


if __name__ == "__main__":
    unittest.main()
