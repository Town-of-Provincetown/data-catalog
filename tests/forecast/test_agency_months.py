import unittest

from forecast.agency_months import START, DAY, partition


class Month(unittest.TestCase):
    def test_midnight_and_gaps(self):
        doc = {'features': [{'properties': {'time': '2025-03-0'+d+'T00:00:00Z'}} for d in '13']}
        result = partition(doc, 'usgs', START, START+2*DAY)
        self.assertEqual(dict(result), {START.date(): doc['features'][:1]})

    def test_duplicates_outside_or_synthetic(self):
        row = {'t': '2025-03-01 00:06'}
        for records in ([row, row], [{'t': '2025-03-02 00:00'}], [dict(row, synthetic=True)]):
            with self.assertRaises(ValueError):
                partition({'predictions': records}, 'coops', START, START+DAY)
