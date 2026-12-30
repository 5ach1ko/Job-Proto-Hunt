import unittest
from datetime import datetime, timedelta, timezone
import job_sort


class ParseTests(unittest.TestCase):
    def test_parse_utc(self):
        expected = datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
        aware = datetime(2024, 1, 2, 5, 4, 5, tzinfo=timezone(timedelta(hours=2)))
        for value in [
            '2024-01-02T03:04:05Z',
            '2024-01-02T03:04:05z',
            '2024-01-02 03:04:05',
            '2024-01-02T05:04:05+02:00',
            datetime(2024, 1, 2, 3, 4, 5),
            aware,
        ]:
            with self.subTest(value=value):
                parsed = job_sort.parse_utc(value)
                if isinstance(value, datetime):
                    expected_value = (value.replace(tzinfo=timezone.utc)
                                      if value.tzinfo is None
                                      else value.astimezone(timezone.utc))
                else:
                    expected_value = expected
                self.assertEqual(parsed, expected_value)
                self.assertEqual(parsed.utcoffset(), timedelta(0))
        for value in [None, '', '   ', 'not a date']:
            with self.subTest(value=value):
                self.assertIsNone(job_sort.parse_utc(value))

    def test_parse_utc_boundary_overflow(self):
        self.assertIsNone(job_sort.parse_utc('0001-01-01T00:00:00+05:00'))
        self.assertIsNone(job_sort.parse_utc('9999-12-31T23:59:59-05:00'))

    def test_local_date(self):
        parsed = job_sort.parse_utc('2024-01-02T03:04:05Z')
        self.assertEqual(job_sort.local_date('2024-01-02T03:04:05Z'),
                         parsed.astimezone().date().isoformat())
        for value in [None, '', '   ', 'not a date']:
            with self.subTest(value=value):
                self.assertEqual(job_sort.local_date(value), '')

    def test_local_date_boundary_overflow(self):
        self.assertEqual(job_sort.local_date('9999-12-31T23:59:59Z'), '9999-12-31')
        self.assertEqual(job_sort.local_date('0001-01-01T00:00:00Z'), '0001-01-01')


class NumberSortTests(unittest.TestCase):
    def test_malformed_percentages_zero_and_stable_blanks(self):
        items = [
            ('bad1', '4%5'),
            ('ten', '10%'),
            ('zero', 0),
            ('bad2', '50%%'),
            ('half', '2.5%'),
            ('zerostr', '0'),
            ('blank', ''),
            ('neg', '-3%'),
            ('bad3', '%50'),
            ('none', None),
            ('five', 5),
        ]
        getter = lambda item: item[1]
        ascending = [item[0] for item in job_sort.sort_number(items, getter)]
        self.assertEqual(
            ascending,
            ['neg', 'zero', 'zerostr', 'half', 'five', 'ten',
             'bad1', 'bad2', 'blank', 'bad3', 'none'],
        )
        descending = [item[0] for item in job_sort.sort_number(items, getter, descending=True)]
        self.assertEqual(
            descending,
            ['ten', 'five', 'half', 'zero', 'zerostr', 'neg',
             'bad1', 'bad2', 'blank', 'bad3', 'none'],
        )

    def test_number_conversion(self):
        self.assertEqual(job_sort._to_number('0'), 0)
        self.assertEqual(job_sort._to_number('0%'), 0)
        self.assertEqual(job_sort._to_number(' 50 % '), 50)
        for value in ['4%5', '50%%', '%50', '%', '%%', '', None, 'n/a']:
            with self.subTest(value=value):
                self.assertIsNone(job_sort._to_number(value))


class TextSortTests(unittest.TestCase):
    def test_stable_blanks(self):
        items = [
            ('b', 'b'),
            ('blank1', ''),
            ('a', 'a'),
            ('none', None),
            ('blank2', '   '),
            ('c', 'c'),
        ]
        getter = lambda item: item[1]
        ascending = [item[0] for item in job_sort.sort_text(items, getter)]
        self.assertEqual(ascending[:3], ['a', 'b', 'c'])
        self.assertEqual(ascending[3:], ['blank1', 'none', 'blank2'])
        descending = [item[0] for item in job_sort.sort_text(items, getter, descending=True)]
        self.assertEqual(descending[:3], ['c', 'b', 'a'])
        self.assertEqual(descending[3:], ['blank1', 'none', 'blank2'])


class DateTimeSortTests(unittest.TestCase):
    def test_datetime_sort_and_stable_blanks(self):
        items = [
            ('third', '2024-01-01T04:00:00+02:00'),
            ('invalid', 'bad'),
            ('first', '2024-01-01T00:00:00Z'),
            ('overflow', '9999-12-31T23:59:59-05:00'),
            ('second', '2024-01-01 01:00:00'),
            ('blank', ''),
            ('none', None),
        ]
        getter = lambda item: item[1]
        ascending = [item[0] for item in job_sort.sort_datetime(items, getter)]
        self.assertEqual(
            ascending,
            ['first', 'second', 'third', 'invalid', 'overflow', 'blank', 'none'],
        )
        descending = [item[0] for item in job_sort.sort_datetime(items, getter, descending=True)]
        self.assertEqual(
            descending,
            ['third', 'second', 'first', 'invalid', 'overflow', 'blank', 'none'],
        )
