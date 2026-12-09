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


class TestSecondPass(TestCase):
    def _report(self, operations, positions=None, events=(), renames=()):
        b3 = {}
        for op in operations:
            b3.setdefault(op.stock, []).append(op)
        report = Report(positions or {}, {YEAR: b3}, events=events, renames=renames)
        report.prepare()
        return report

    def test_fraction_auction_is_not_day_trade(self):
        # the auction of fractions lands on a day the investor also bought
        _, events = parse_events(
            [
                {
                    'tipo': 'bonificacao',
                    'data': '2024-04-30',
                    'codigo': 'AAAA3',
                    'percentual': 10,
                    'custo-unitario': 1.0,
                },
                {
                    'tipo': 'leilao-fracao',
                    'data': '2024-06-10',
                    'codigo': 'AAAA3',
                    'quantidade': 0.4,
                    'valor': 4.0,
                },
            ]
        )
        report = self._report(
            [data.Buy('AAAA3', 10, 10.0, d(6, 10))],
            {'AAAA3': {'total': 40.0, 'quantidade': 4}},
            events,
        )
        self.assertAlmostEqual(report.stocks[0].accumulated_quantity(), 14)
        self.assertAlmostEqual(report.summary[5].sales, 4.0)

    def test_event_under_old_ticker_follows_rename(self):
        _, events = parse_events(
            [
                {
                    'tipo': 'desdobramento',
                    'data': '2024-03-01',
                    'codigo': 'OLD3',
                    'fator': 2,
                }
            ]
        )
        report = self._report(
            [data.Sell('NEW3', 20, 6.0, d(5, 2))],
            {'OLD3': {'total': 100.0, 'quantidade': 10}},
            events,
            renames=[(d(6), 'OLD3', 'NEW3')],
        )
        self.assertEqual([s.stock for s in report.stocks], ['NEW3'])
        self.assertAlmostEqual(report.profit(), 20.0)

    def test_exactly_20k_with_float_noise_is_exempt(self):
        # 672.33 + 2797.84 + 16529.83 is 20000.000000000004 in floats
        positions = {
            'AAAA3': {'total': 600.0, 'quantidade': 1},
            'BBBB3': {'total': 2700.0, 'quantidade': 1},
            'CCCC3': {'total': 16000.0, 'quantidade': 1},
        }
        report = self._report(
            [
                data.Sell('AAAA3', 1, 672.33, d(3)),
                data.Sell('BBBB3', 1, 2797.84, d(3)),
                data.Sell('CCCC3', 1, 16529.83, d(3)),
            ],
            positions,
        )
        self.assertTrue(report.summary[2].exempt)

    def test_irrf_carried_to_next_taxable_month(self):
        positions = {'AAAA3': {'total': 60000.0, 'quantidade': 2000}}
        report = self._report(
            [
                # March: R$ 25k sold at a loss, IRRF 1.25 withheld and not deducted
                data.Sell('AAAA3', 1000, 25.0, d(3)),
                # May: R$ 40k sold, gain 10k, IR 1500 - 2 (May) - 1.25 (March)
                data.Sell('AAAA3', 1000, 40.0, d(5)),
            ],
            positions,
        )
        with self.assertLogs('taxes.report', level='INFO') as logs:
            report.losses()
        may = [line for line in logs.output if 'May Mercado' in line][0]
        self.assertIn('IRRF deduzido 3.25', may)
        # 5000 loss from March compensated: (10000 - 5000) * 15% - 3.25
        self.assertIn('DARF 6015 a pagar 746.75', may)

    def test_bonus_without_position_raises(self):
        with self.assertRaises(ValueError):
            data.YearOperations(
                'AAAA3', YEAR, {}, [], [data.Bonus('AAAA3', d(4), 5.0, quantity=10)]
            )

    def test_events_validation(self):
        for raw in (
            {'tipo': 'x'},
            ['not a dict'],
            [
                {
                    'tipo': 'bonificacao',
                    'data': '2024-04-30',
                    'codigo': 'B',
                    'quantidade': '71',
                    'custo-unitario': 5.0,
                }
            ],
            [
                {
                    'tipo': 'bonificacao',
                    'data': '2024-04-30',
                    'codigo': 'B',
                    'percentual': -10,
                    'custo-unitario': 5.0,
                }
            ],
        ):
            with self.assertRaises(InputError):
                parse_events(raw)


class TestThirdSweep(TestCase):
    def test_large_line_with_rounded_price_is_accepted(self):
        import os
        import tempfile

        from openpyxl import Workbook

        from taxes.file_handlers import _parse_b3_file

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = 'Negociação'
        sheet.append(
            [
                'Data do Negócio',
                'Tipo de Movimentação',
                'Mercado',
                'Prazo/Vencimento',
                'Instituição',
                'Código de Negociação',
                'Quantidade',
                'Preço',
                'Valor',
            ]
        )
        # 1000 shares at an average of 10.0049, shown as Preço 10.00
        sheet.append(
            [
                '02/01/2024',
                'Compra',
                'Mercado à Vista',
                '-',
                'X',
                'PETR4',
                1000,
                10.0,
                10004.9,
            ]
        )
        # a typo in Valor is still caught
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'b3.xlsx')
            workbook.save(path)
            stocks = _parse_b3_file(path)
            self.assertEqual(stocks[2024]['PETR4'][0].total, 10004.9)

            sheet.append(
                [
                    '03/01/2024',
                    'Compra',
                    'Mercado à Vista',
                    '-',
                    'X',
                    'VALE3',
                    10,
                    60.0,
                    660.0,
                ]
            )
            workbook.save(path)
            with self.assertRaises(InputError):
                _parse_b3_file(path)

    def test_zero_value_fraction_auction(self):
        _, events = parse_events(
            [
                {
                    'tipo': 'leilao-fracao',
                    'data': '2024-03-10',
                    'codigo': 'AAAA3',
                    'quantidade': 0.4,
                    'valor': 0,
                }
            ]
        )
        report = Report(
            {'AAAA3': {'total': 104.0, 'quantidade': 10.4}},
            {YEAR: {'AAAA3': [data.Buy('AAAA3', 5, 10.0, d(2, 5), 50.0)]}},
            events=events,
        )
        report.prepare()
        self.assertAlmostEqual(report.stocks[0].accumulated_quantity(), 15)

    def test_event_tickers_are_normalized(self):
        renames, events = parse_events(
            [
                {
                    'tipo': 'desdobramento',
                    'data': '2024-03-10',
                    'codigo': 'aaaa3 ',
                    'fator': 2,
                },
                {
                    'tipo': 'mudanca-codigo',
                    'data': '2024-05-10',
                    'codigo': 'aaaa3f',
                    'novo-codigo': 'bbbb3',
                },
            ]
        )
        self.assertEqual(events[0].stock, 'AAAA3')
        self.assertEqual(renames[0][1:], ('AAAA3', 'BBBB3'))

    def test_position_tickers_are_normalized(self):
        from taxes.file_handlers import normalize_positions

        positions = normalize_positions({'petr4': {'total': 10, 'quantidade': 1}})
        self.assertEqual(list(positions), ['PETR4'])
        with self.assertRaises(InputError):
            normalize_positions(
                {
                    'PETR4': {'total': 10, 'quantidade': 1},
                    'PETR4F': {'total': 10, 'quantidade': 1},
                }
            )

    def test_positions_must_be_objects(self):
        with self.assertRaises(InputError):
            validate_positions([])
        with self.assertRaises(InputError):
            validate_positions({'A': 100})

    def test_split_factor_direction(self):
        for kind, factor in (
            ('grupamento', 10),
            ('desdobramento', 0.5),
            ('desdobramento', 1),
        ):
            with self.assertRaises(InputError):
                parse_events(
                    [
                        {
                            'tipo': kind,
                            'data': '2024-03-10',
                            'codigo': 'A',
                            'fator': factor,
                        }
                    ]
                )
        parse_events(
            [{'tipo': 'grupamento', 'data': '2024-03-10', 'codigo': 'A', 'fator': 0.1}]
        )


class TestFourthSweep(TestCase):
    def _split(self, **extra):
        raw = {'tipo': 'desdobramento', 'data': '2024-04-16', 'codigo': 'A', 'fator': 2}
        raw.update(extra)
        return parse_events([raw])

    def test_adjusted_history_must_be_boolean(self):
        # bool('false') is True: the string used to turn the flag on
        for value in ('false', 'true', 0, 1):
            with self.assertRaises(InputError):
                self._split(**{'historico-ajustado': value})
        adjusted = self._split(**{'historico-ajustado': True})[1][0]
        self.assertTrue(adjusted.adjusted_history)
        self.assertFalse(self._split()[1][0].adjusted_history)

    def test_unknown_event_field_warns(self):
        with self.assertLogs('taxes.file_handlers', level='WARNING') as logs:
            self._split(historico_ajustado=True)
        self.assertIn('historico_ajustado', logs.output[0])
        with self.assertNoLogs('taxes.file_handlers', level='WARNING'):
            self._split(observacao='nota livre')

    def test_non_finite_numbers_rejected(self):
        for details in (
            {'total': float('nan'), 'quantidade': 10},
            {'total': 10, 'quantidade': float('inf')},
            {'total': 105, 'quantidade': 10, 'preco-medio': '10.5'},
        ):
            with self.assertRaises(InputError):
                validate_positions({'A': details})
        with self.assertRaises(InputError):
            self._split(fator=float('inf'))

    def test_rename_to_same_ticker_rejected(self):
        with self.assertRaises(InputError):
            parse_events(
                [
                    {
                        'tipo': 'mudanca-codigo',
                        'data': '2024-03-10',
                        'codigo': 'ACAO3F',
                        'novo-codigo': 'ACAO3',
                    }
                ]
            )

    def test_rename_into_held_ticker_merges_positions(self):
        # CPLE5 -> CPLE3 migration while already holding CPLE3
        positions = {
            'OLD5': {'total': 100.0, 'quantidade': 10},
            'NEW3': {'total': 300.0, 'quantidade': 10},
        }
        report = Report(
            positions,
            {YEAR: {'NEW3': [data.Sell('NEW3', 5, 30.0, d(6), 150.0)]}},
            renames=[(d(3), 'OLD5', 'NEW3')],
        )
        report.prepare()
        self.assertEqual([s.stock for s in report.stocks], ['NEW3'])
        stock = report.stocks[0]
        self.assertEqual(stock.previous_quantity, 20)
        self.assertAlmostEqual(stock.previous_total, 400.0)
        # average 20.00: 5 sold at 30.00 -> 50.00 profit
        self.assertAlmostEqual(report.profit(), 50.0)
        self.assertAlmostEqual(stock.position_total(), 300.0)

    def test_adjusted_split_bought_during_year_does_not_warn(self):
        buy = data.Buy('A', 10, 5.0, d(2, 5))
        split = data.Split('A', d(4, 16), 2, adjusted_history=True)
        with self.assertNoLogs('taxes.data', level='WARNING'):
            year = data.YearOperations('A', YEAR, {}, [buy], [split])
        self.assertEqual(year.accumulated_quantity(), 10)
        # nothing held and nothing traded before the ex-date: still a warning
        late = data.Buy('A', 10, 5.0, d(5, 5))
        with self.assertLogs('taxes.data', level='WARNING'):
            data.YearOperations('A', YEAR, {}, [late], [split])
