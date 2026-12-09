from datetime import date
from unittest import TestCase

from taxes import data
from taxes.file_handlers import InputError
from taxes.file_handlers import normalize_ticker
from taxes.file_handlers import parse_events
from taxes.file_handlers import validate_positions
from taxes.report import Report

YEAR = 2024


def d(month, day=1):
    return date(YEAR, month, day)


class TestOperationValue(TestCase):
    def test_uses_b3_value_when_available(self):
        op = data.Sell('STOC4', 10, 3.33, d(1), value=33.32)
        self.assertEqual(op.total, 33.32)


class TestPositionChecks(TestCase):
    def test_oversell_raises(self):
        with self.assertRaises(data.OversellError):
            data.YearOperations(
                'STOC4',
                YEAR,
                {'total': 10.0, 'quantidade': 10},
                [data.Sell('STOC4', 11, 1.0, d(2))],
            )

    def test_sell_without_position_raises(self):
        with self.assertRaises(data.OversellError):
            data.YearOperations('STOC4', YEAR, {}, [data.Sell('STOC4', 1, 1.0, d(2))])

    def test_fractions_zero_position(self):
        year = data.YearOperations(
            'STOC4',
            YEAR,
            {'total': 10.0, 'quantidade': 0.1},
            [data.Sell('STOC4', 0.1, 120.0, d(2), value=12.0)],
        )
        self.assertEqual(year.accumulated_quantity(), 0)
        self.assertEqual(year.accumulated_average(), 0.0)


class TestCorporateEvents(TestCase):
    def test_split(self):
        # bought before a 1:2 split, sold after it
        year = data.YearOperations(
            'STOC4',
            YEAR,
            {},
            [data.Buy('STOC4', 10, 50.0, d(2)), data.Sell('STOC4', 10, 26.0, d(5))],
            [data.Split('STOC4', d(4, 16), 2)],
        )
        year.calculate_loss_or_profit()
        self.assertAlmostEqual(year.operation_results[4], 10.0)
        self.assertEqual(year.accumulated_quantity(), 10)
        self.assertAlmostEqual(year.position_total(), 250.0)

    def test_split_with_adjusted_history(self):
        # B3 already shows the January trade adjusted: only the opening position changes
        year = data.YearOperations(
            'STOC4',
            YEAR,
            {'total': 100.0, 'quantidade': 10},
            [data.Sell('STOC4', 2, 6.0, d(1, 3))],
            [data.Split('STOC4', d(4, 15), 2, adjusted_history=True)],
        )
        year.calculate_loss_or_profit()
        self.assertAlmostEqual(year.operation_results[0], 2.0)
        self.assertEqual(year.accumulated_quantity(), 18)

    def test_bonus_percent(self):
        year = data.YearOperations(
            'STOC4',
            YEAR,
            {'total': 1000.0, 'quantidade': 100},
            [],
            [data.Bonus('STOC4', d(4, 30), 5.0, percent=30)],
        )
        self.assertAlmostEqual(year.accumulated_quantity(), 130)
        self.assertAlmostEqual(year.position_total(), 1150.0)
        self.assertEqual(year.accumulated_quantity(month=3), 100)

    def test_parse_events(self):
        renames, events = parse_events(
            [
                {
                    'tipo': 'desdobramento',
                    'data': '2024-04-16',
                    'codigo': 'A',
                    'fator': 2,
                },
                {
                    'tipo': 'bonificacao',
                    'data': '2024-04-30',
                    'codigo': 'B',
                    'quantidade': 71,
                    'custo-unitario': 5.0,
                },
                {
                    'tipo': 'leilao-fracao',
                    'data': '2024-06-10',
                    'codigo': 'B',
                    'quantidade': 0.4,
                    'valor': 4.0,
                },
                {
                    'tipo': 'mudanca-codigo',
                    'data': '2024-01-01',
                    'codigo': 'C',
                    'novo-codigo': 'D',
                },
            ]
        )
        self.assertEqual(renames, [(date(2024, 1, 1), 'C', 'D')])
        self.assertIsInstance(events[0], data.Split)
        self.assertIsInstance(events[1], data.Bonus)
        self.assertIsInstance(events[2], data.Sell)
        self.assertEqual(events[2].total, 4.0)

    def test_parse_events_invalid(self):
        with self.assertRaises(InputError):
            parse_events(
                [
                    {
                        'tipo': 'bonificacao',
                        'data': '2024-04-30',
                        'codigo': 'B',
                        'custo-unitario': 5.0,
                    }
                ]
            )
        with self.assertRaises(InputError):
            parse_events([{'tipo': 'xyz', 'data': '2024-04-30', 'codigo': 'B'}])


class TestInputValidation(TestCase):
    def test_total_required(self):
        with self.assertRaises(InputError):
            validate_positions({'A': {'quantidade': 1, 'preco-medio': 1.0}})

    def test_inconsistent_average(self):
        # preco-medio typed wrong: does not match total / quantidade
        with self.assertRaises(InputError):
            validate_positions(
                {'A': {'quantidade': 100, 'preco-medio': 50.0, 'total': 2000.0}}
            )

    def test_preco_medio_optional(self):
        validate_positions({'A': {'quantidade': 1000, 'total': 30151.21}})

    def test_fractional_ticker(self):
        self.assertEqual(normalize_ticker('PETR4F'), 'PETR4')
        self.assertEqual(normalize_ticker('TAEE11F'), 'TAEE11')
        self.assertEqual(normalize_ticker('PETR4'), 'PETR4')


class TestReport(TestCase):
    def _report(self, operations, positions=None, previous_loss=0.0, renames=()):
        b3 = {}
        for op in operations:
            b3.setdefault(op.stock, []).append(op)
        report = Report(
            positions or {}, {YEAR: b3}, renames=renames, previous_loss=previous_loss
        )
        report.prepare()
        return report

    def test_exemption_uses_all_stocks_sales(self):
        positions = {
            'AAAA3': {'total': 10000.0, 'quantidade': 1000},
            'BBBB3': {'total': 10000.0, 'quantidade': 1000},
        }
        report = self._report(
            [
                data.Sell('AAAA3', 1000, 15.0, d(3)),
                data.Sell('BBBB3', 1000, 15.0, d(3)),
            ],
            positions,
        )
        # R$ 30k sold in March: not exempt even though each stock sold < 20k
        self.assertFalse(report.summary[2].exempt)
        self.assertEqual(report.profit(), 0.0)
        results, _ = report.losses()
        self.assertAlmostEqual(results[2], 10000.0)

    def test_exempt_gain_not_in_renda_variavel(self):
        positions = {'AAAA3': {'total': 1000.0, 'quantidade': 100}}
        report = self._report(
            [
                data.Sell('AAAA3', 50, 12.0, d(3)),
                data.Sell('AAAA3', 50, 8.0, d(5)),
            ],
            positions,
        )
        self.assertAlmostEqual(report.profit(), 100.0)
        results, loss = report.losses()
        self.assertEqual(results[2], 0.0)
        self.assertAlmostEqual(results[4], -100.0)
        self.assertAlmostEqual(loss, 100.0)

    def test_exactly_20k_is_exempt(self):
        positions = {'AAAA3': {'total': 1000.0, 'quantidade': 1000}}
        report = self._report([data.Sell('AAAA3', 1000, 20.0, d(3))], positions)
        self.assertTrue(report.summary[2].exempt)

    def test_loss_compensation(self):
        positions = {'AAAA3': {'total': 25000.0, 'quantidade': 1000}}
        report = self._report(
            [data.Sell('AAAA3', 1000, 30.0, d(3))], positions, previous_loss=1000.0
        )
        results, loss = report.losses()
        self.assertAlmostEqual(results[2], 5000.0)
        self.assertEqual(loss, 0.0)

    def test_rename(self):
        positions = {'OLD6': {'total': 100.0, 'quantidade': 10}}
        report = self._report(
            [data.Sell('NEW5', 10, 12.0, d(3))],
            positions,
            renames=[(date(YEAR, 1, 1), 'OLD6', 'NEW5')],
        )
        self.assertEqual([s.stock for s in report.stocks], ['NEW5'])
        self.assertAlmostEqual(report.profit(), 20.0)
