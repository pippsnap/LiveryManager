"""Turning the folder tree into aircraft and liveries."""

from liverymanager.scanner import parse_acf, pick_primary_acf, scan

from .support import InstallTestCase


class ScanTests(InstallTestCase):
    def setUp(self):
        super().setUp()
        self.lib = scan(self.root)

    def names(self):
        return {ac.name for ac in self.lib.aircraft}

    def aircraft(self, name):
        return next(ac for ac in self.lib.aircraft if ac.name == name)

    def test_finds_every_aircraft(self):
        self.assertEqual(self.names(), {"Cessna Skyhawk", "ToLiSs A321 Hi Def", "ASK 21"})

    def test_reads_the_display_name_from_the_acf(self):
        self.assertEqual(self.aircraft("Cessna Skyhawk").icao, "C172")
        self.assertEqual(self.aircraft("ToLiSs A321 Hi Def").author, "Gliding Kiwi")

    def test_prefers_the_main_acf_over_variants(self):
        # a321_XP11_StdDef.acf must not win, or the name would be "WRONG VARIANT".
        self.assertEqual(self.aircraft("ToLiSs A321 Hi Def").name, "ToLiSs A321 Hi Def")

    def test_publisher_is_the_folder_under_aircraft(self):
        self.assertEqual(self.aircraft("Cessna Skyhawk").publisher, "Laminar Research")
        self.assertEqual(self.aircraft("ToLiSs A321 Hi Def").publisher, "")

    def test_manufacturer_is_derived_by_every_available_route(self):
        # Name, folder and ICAO code respectively - see brands.py.
        self.assertEqual(self.aircraft("Cessna Skyhawk").manufacturer, "Cessna")
        self.assertEqual(self.aircraft("ASK 21").manufacturer, "Schleicher")
        self.assertEqual(self.aircraft("ToLiSs A321 Hi Def").manufacturer, "Airbus")

    def test_developer_survives_an_addon_with_no_publisher_folder(self):
        self.assertEqual(self.aircraft("Cessna Skyhawk").developer, "Laminar Research")
        self.assertEqual(self.aircraft("ToLiSs A321 Hi Def").developer, "ToLiss")

    def test_aircraft_are_sorted_by_manufacturer_then_name(self):
        order = [(ac.manufacturer, ac.name) for ac in self.lib.aircraft]
        self.assertEqual(order, sorted(order, key=lambda p: (p[0].lower(), p[1].lower())))

    def test_counts_liveries_per_aircraft(self):
        self.assertEqual(len(self.aircraft("Cessna Skyhawk").liveries), 3)
        self.assertEqual(len(self.aircraft("ToLiSs A321 Hi Def").liveries), 3)
        self.assertEqual(len(self.aircraft("ASK 21").liveries), 0)

    def test_aircraft_without_liveries_folder_is_flagged(self):
        self.assertTrue(any("No liveries folder" in i for i in self.aircraft("ASK 21").issues))

    def test_measures_size_and_textures(self):
        blue = next(lv for lv in self.lib.liveries if lv.name == "Blue Stripes")
        self.assertEqual(blue.texture_count, 3)
        self.assertEqual(blue.file_count, 3)
        self.assertGreater(blue.size_bytes, 1000)

    def test_counts_nested_objects_folder(self):
        livery = next(lv for lv in self.lib.liveries if lv.name.startswith("[CFM]"))
        self.assertTrue(livery.has_objects)
        self.assertEqual(livery.texture_count, 3)  # two paints plus the nested dds

    def test_parses_tags_and_author_from_the_folder_name(self):
        livery = next(lv for lv in self.lib.liveries if lv.name.startswith("[CFM]"))
        self.assertEqual(livery.tags, ["CFM"])
        self.assertEqual(livery.author, "Christoph_T")

    def test_collects_readme_files(self):
        livery = next(lv for lv in self.lib.liveries if lv.name.startswith("[CFM]"))
        self.assertEqual(livery.notes, ["readme.txt"])

    def test_flags_an_empty_livery(self):
        livery = next(lv for lv in self.lib.liveries if lv.name == "Empty Livery")
        self.assertIn("Folder is empty", livery.issues)

    def test_flags_a_pack_that_was_never_unzipped(self):
        livery = next(lv for lv in self.lib.liveries if lv.name == "Broken Pack")
        joined = " ".join(livery.issues)
        self.assertIn("archive", joined)
        self.assertIn("No texture files", joined)

    def test_preview_matches_the_airframe_not_whatever_sorts_first(self):
        # a319_icon11.png sorts first and is a different aeroplane; the a321
        # icon wins despite its _StdDef qualifier, which is only a detail level.
        livery = next(
            lv for lv in self.aircraft("ToLiSs A321 Hi Def").liveries if lv.name == "[IAE] Air France"
        )
        self.assertEqual(livery.preview.name, "a321_StdDef_icon11.png")

    def test_picks_a_preview_image(self):
        blue = next(lv for lv in self.lib.liveries if lv.name == "Blue Stripes")
        self.assertIsNotNone(blue.preview)

    def test_everything_starts_enabled(self):
        stats = self.lib.stats()
        self.assertEqual(stats["liveries"], 6)
        self.assertEqual(stats["enabled"], 6)
        self.assertEqual(stats["disabled"], 0)

    def test_ids_are_stable_between_scans(self):
        again = scan(self.root)
        self.assertEqual(
            sorted(lv.id for lv in self.lib.liveries),
            sorted(lv.id for lv in again.liveries),
        )

    def test_scanning_a_folder_without_aircraft_is_not_an_error(self):
        empty = self.root.parent / "empty"
        empty.mkdir()
        self.assertEqual(scan(empty).stats()["aircraft"], 0)


class AcfTests(InstallTestCase):
    def test_reads_properties(self):
        path = self.root / "Aircraft" / "Laminar Research" / "Cessna 172 SP" / "Cessna_172SP.acf"
        props = parse_acf(path)
        self.assertEqual(props["_name"], "Cessna Skyhawk")
        self.assertEqual(props["_ICAO"], "C172")

    def test_missing_file_yields_nothing(self):
        self.assertEqual(parse_acf(self.root / "nope.acf"), {})

    def test_variant_ranking(self):
        base = self.root / "Aircraft" / "ToLissA321_V1p9p1"
        chosen = pick_primary_acf([base / "a321_XP11_StdDef.acf", base / "a321.acf"])
        self.assertEqual(chosen.name, "a321.acf")

    def test_ranking_with_no_files(self):
        self.assertIsNone(pick_primary_acf([]))
