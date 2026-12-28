"""MCP: опыт против расчёта — условия, неопределённость, конвергенция."""
import unittest
from postprocessing.measurement_compare import (
    compare_measurements, parse_measurements_csv)


class Measurements(unittest.TestCase):
    def test_csv_decimal_and_matched(self):
        text = ('aoa;speed_kmh;altitude_m;cl;cd;uncertainty_cl;source\n'
                '4;250;0;0,50;0,025;0,03;труба\n')
        observations = parse_measurements_csv(text)
        simulations = [dict(aoa=4, speed=250/3.6, altitude=0,
                            cl=.55, cd=.028, converged=True)]
        report = compare_measurements(observations, simulations)
        self.assertEqual(report['matched_converged'], 1)
        self.assertAlmostEqual(report['summary']['cl']['rmse'], .05)
        row = report['points'][0]
        self.assertEqual(row['status'], 'matched')
        self.assertTrue(row['differences']['cl']['outside_uncertainty'])
        self.assertAlmostEqual(row['differences']['cd']['delta'], .003)
        self.assertTrue(any('Геометрия' in s for s in report['flags']))

    def test_no_guessing_or_fake_success(self):
        obs = [dict(aoa=4, speed_kmh=250, altitude_m=0, cl=.5)]
        self.assertEqual(compare_measurements(obs, [dict(aoa=4, cl=.5,
                         converged=True)])['points'][0]['status'], 'missing_metadata')
        wrong_speed = [dict(aoa=4, speed=800/3.6, altitude=0,
                            cl=.5, converged=True)]
        self.assertEqual(compare_measurements(obs, wrong_speed)['points'][0]['status'],
                         'unmatched')
        bad = [dict(aoa=4, speed=250/3.6, altitude=0,
                    cl=.5, converged=False)]
        report = compare_measurements(obs, bad)
        self.assertEqual(report['points'][0]['status'], 'review')
        self.assertEqual(report['matched_converged'], 0)
        self.assertEqual(report['summary'], {})
        ambiguous = [dict(bad[0], converged=True)]*2
        self.assertEqual(compare_measurements(obs, ambiguous)['points'][0]['status'],
                         'ambiguous')

    def test_flap_and_geometry_need_matching_metadata(self):
        obs = [dict(aoa=4, speed_kmh=250, altitude_m=0, cl=.5)]
        base = dict(aoa=4, speed=250/3.6, altitude=0,
                    cl=.55, converged=True, geometry_ref='wing-A')
        report = compare_measurements(obs, [dict(base, flap_angle=20)])
        self.assertEqual(report['points'][0]['status'], 'missing_metadata')
        report = compare_measurements([dict(obs[0], flap_angle=20)], [base])
        self.assertEqual(report['points'][0]['status'], 'missing_metadata')
        report = compare_measurements([dict(obs[0], geometry_ref='wing-B')], [base])
        self.assertEqual(report['points'][0]['status'], 'unmatched')
        report = compare_measurements([dict(obs[0], geometry_ref='wing-A')],
                                      [dict(base, geometry_ref=None)])
        self.assertEqual(report['points'][0]['status'], 'missing_metadata')
        report = compare_measurements([dict(obs[0], geometry_ref='wing-A',
                                            flap_angle=20)],
                                      [dict(base, flap_angle=20)])
        self.assertEqual(report['points'][0]['status'], 'matched')

    def test_reject_bad_units_and_values(self):
        for obs in ([dict(aoa=4, cl=.5)],
                    [dict(aoa=4, speed_kmh=250, speed_m_s=70, cl=.5)],
                    [dict(aoa=4, speed_kmh=250, cl=float('nan'))],
                    [dict(aoa=4, speed_kmh=250, cd=-.01)],
                    [dict(aoa=4, speed_kmh=250, cl=.5, uncertainty_cl=-.1)]):
            with self.subTest(obs=obs), self.assertRaises(ValueError):
                compare_measurements(obs, [])
        with self.assertRaises(ValueError):
            parse_measurements_csv('aoa,cl\n4,.5')


if __name__ == '__main__':
    unittest.main()
