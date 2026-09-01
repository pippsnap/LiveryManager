"""Identifying the aircraft's maker and the add-on's developer.

Pure string work over the tables in brands.py, so these need no install.
"""

import unittest

from liverymanager.brands import identify_developer, identify_manufacturer


class ManufacturerTests(unittest.TestCase):
    def test_reads_the_maker_out_of_the_aircraft_name(self):
        self.assertEqual(identify_manufacturer("Boeing 737-800"), "Boeing")
        self.assertEqual(identify_manufacturer("Cessna Skyhawk"), "Cessna")
        self.assertEqual(identify_manufacturer("Cirrus Vision SF50"), "Cirrus")

    def test_falls_back_to_the_folder_when_the_name_omits_the_maker(self):
        # Laminar names these after the type alone; the folder carries the maker.
        self.assertEqual(identify_manufacturer("F-14 Tomcat", "Grumman F-14 Tomcat"), "Grumman")
        self.assertEqual(
            identify_manufacturer("F-4 Phantom II", "McDonnell Douglas F-4 Phantom II"),
            "McDonnell Douglas",
        )
        self.assertEqual(identify_manufacturer("ALIA 250", "BETA Technologies Alia-250"), "BETA Technologies")

    def test_falls_back_to_the_icao_code_when_nothing_names_a_maker(self):
        # Payware named after its developer: only the type code gives it away.
        self.assertEqual(identify_manufacturer("ToLiSs A321 Hi Def", "ToLissA321_V1p9p1", "A321"), "Airbus")
        self.assertEqual(identify_manufacturer("ToLiSs A319 Hi Def", "ToLissA319_V1p12p1", "A319"), "Airbus")

    def test_a_named_maker_beats_the_icao_guess(self):
        # C130 would look like a Cessna to the code table, and is not one.
        self.assertEqual(identify_manufacturer("C-130 Hercules", "Lockheed C-130", "C130"), "Lockheed")

    def test_longer_aliases_win_so_similar_makers_do_not_collide(self):
        # "Robinson R22 Beta II" holds both "robinson" and "beta".
        self.assertEqual(identify_manufacturer("Robinson R22 Beta II"), "Robinson")
        self.assertEqual(identify_manufacturer("Van's RV-10", "Van's Aircraft RV-10"), "Van's Aircraft")

    def test_curly_apostrophes_still_match(self):
        self.assertEqual(identify_manufacturer("Van’s RV-10"), "Van's Aircraft")

    def test_unknown_aircraft_are_left_unlabelled(self):
        self.assertEqual(identify_manufacturer("Some Homebuilt", "Homebuilt", "ZZZZ"), "")
        self.assertEqual(identify_manufacturer(""), "")


class DeveloperTests(unittest.TestCase):
    def test_a_publisher_folder_is_taken_as_the_developer(self):
        self.assertEqual(identify_developer("Laminar Research", "Cessna Skyhawk", "Cessna 172 SP"), "Laminar Research")
        self.assertEqual(
            identify_developer("FlightFactor & StepToSky", "Boeing 757-RF XP12", "Boeing 757 Pro Extended"),
            "FlightFactor & StepToSky",
        )

    def test_top_level_addons_are_identified_from_their_folder(self):
        # These install straight into Aircraft/ and so have no publisher folder.
        self.assertEqual(identify_developer("", "ToLiSs A321 Hi Def", "ToLissA321_V1p9p1"), "ToLiss")
        self.assertEqual(identify_developer("", "X-Works Airbus A330-200", "Airbus A330-200 Family V1.5"), "X-Works")

    def test_unknown_addons_are_left_unlabelled(self):
        self.assertEqual(identify_developer("", "Mystery Jet", "MysteryJet_v2"), "")


if __name__ == "__main__":
    unittest.main()
