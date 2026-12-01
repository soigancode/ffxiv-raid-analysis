import unittest

from raid_analysis.reporting.job_colours import job_colour


class JobColourTests(unittest.TestCase):
    def test_ff_logs_combatant_subtypes(self):
        self.assertEqual(job_colour("DarkKnight"), "#d126cc")
        self.assertEqual(job_colour("Sage"), "#80a0f0")
        self.assertEqual(job_colour("Bard"), "#91ba5e")
        self.assertEqual(job_colour("Viper"), "#108210")
        self.assertEqual(job_colour("Pictomancer"), "#fc92e1")
        self.assertEqual(job_colour("Beastmaster"), "#91d8e0")
        self.assertEqual(job_colour("BlueMage"), "#2459ff")

    def test_uses_solid_fill_variant_for_gunbreaker(self):
        self.assertEqual(job_colour("Gunbreaker"), "#796d30")

    def test_ff_logs_base_classes(self):
        self.assertEqual(job_colour("Arcanist"), "#2d9b78")
        self.assertEqual(job_colour("Gladiator"), "#a8d2e6")

    def test_unknown_subtypes_get_a_safe_neutral_colour(self):
        for job in [None, "", "NewJob", "red;stroke:url(example)"]:
            with self.subTest(job=job):
                self.assertEqual(job_colour(job), "#a3adb8")
