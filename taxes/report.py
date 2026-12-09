import logging
from calendar import month_name
from dataclasses import dataclass
from dataclasses import replace

from taxes.data import EXEMPTION_LIMIT
from taxes.data import Sell
from taxes.data import YearOperations
from taxes.file_handlers import format_quantity

logger = logging.getLogger(__name__)

TAX_RATE = 0.15
# IRRF "dedo-duro" withheld on sales, deducted from the IR due in the month or,
# when there is no IR due, in the following months
IRRF_RATE = 0.00005
# IRRF up to this value is not withheld
MINIMUM_IRRF = 1.0
# a DARF below this is not paid, it is added to the next one
MINIMUM_DARF = 10.0


@dataclass
class MonthSummary:
    month: int
    sales: float
    result: float

    @property
    def exempt(self):
        return self.sales <= EXEMPTION_LIMIT

    @property
    def exempt_profit(self):
        """Rendimentos isentos (código 20)"""
        return self.result if self.exempt and self.result > 0.0 else 0.0

    @property
    def declared_result(self):
        """Value for Renda Variável: exempt gains are NOT declared there"""
        if self.exempt:
            return min(self.result, 0.0)
        return self.result


def apply_renames(positions, operations, renames, year, events=()):
    """mudanca-codigo: moves positions/operations/events from the old to the new
    ticker. Returns (positions, operations, events)
    """
    positions = dict(positions)
    operations = {stock: list(ops) for stock, ops in operations.items()}
    events = list(events)
    for when, old, new in sorted(renames):
        if when.year > year:
            continue
        if old in positions:
            moved = positions.pop(old)
            if new in positions:
                # conversion into a class already held (CPLE5 -> CPLE3): same
                # security from now on, one weighted average cost
                held = positions[new]
                positions[new] = {
                    'total': held['total'] + moved['total'],
                    'quantidade': held['quantidade'] + moved['quantidade'],
                }
                logger.info('Position %s merged into %s: %s', old, new, positions[new])
            else:
                positions[new] = moved
                logger.info('Position %s renamed to %s', old, new)
        if when.year == year and old in operations:
            for op in operations.pop(old):
                op.stock = new
                operations.setdefault(new, []).append(op)
            logger.info('Operations of %s renamed to %s', old, new)
        if when.year == year:
            for index, event in enumerate(events):
                if event.stock == old and event.date.year == year:
                    events[index] = replace(event, stock=new)
                    logger.info('Event %s renamed to %s', event, new)
    return positions, operations, events


class Report:
    def __init__(
        self, current_position, b3input, events=(), renames=(), previous_loss=0.0
    ):
        # at least one operation is required and 1 year only
        assert len(b3input) == 1
        self.year = list(b3input.keys())[0]
        events = [event for event in events if event.date.year == self.year]
        self.current, self.b3input, self.events = apply_renames(
            current_position, b3input[self.year], renames, self.year, events
        )
        if previous_loss < 0:
            raise ValueError(
                'previous_loss is the loss to compensate, a positive value'
            )
        self.previous_loss = previous_loss
        self.stocks = []
        self.summary = []

    def prepare(self):
        self.stocks = []
        stocks = set(self.b3input) | set(self.current)
        stocks |= {event.stock for event in self.events}
        operations = {stock: list(ops) for stock, ops in self.b3input.items()}
        # sales of fractions (leilão) count as sales
        for event in self.events:
            if isinstance(event, Sell):
                operations.setdefault(event.stock, []).append(event)
        events = [e for e in self.events if not isinstance(e, Sell)]

        for stock in sorted(stocks, key=lambda s: (s not in self.b3input, s)):
            logger.info('--------------')
            ops = operations.get(stock, [])
            input_ = self.current.get(stock, {})
            stock_events = [e for e in events if e.stock == stock]
            if not ops and not stock_events:
                logger.info('%s had no change in %s', stock, self.year)
            else:
                logger.info('Reporting for %s', stock)
                logger.info('Input: %s', input_)
                logger.info('Total operations %s, events %s', len(ops), stock_events)
            year = YearOperations(stock, self.year, input_, ops, stock_events)
            year.calculate_loss_or_profit()
            self.stocks.append(year)

        logger.info('--------------')
        self.summary = []
        for month in range(12):
            # rounded to cents: float noise must not push R$ 20.000,00 over the limit
            sold = round(
                sum(stock.months[month].sell.total for stock in self.stocks), 2
            )
            result = round(
                sum(stock.operation_results[month] for stock in self.stocks), 2
            )
            summary = MonthSummary(month + 1, sold, result)
            self.summary.append(summary)
            logger.info(
                'On %s you sold %s total, result %s%s',
                month_name[month + 1],
                round(sold, 2),
                round(result, 2),
                '' if summary.exempt else ' -> ABOVE R$ 20.000,00, TAXABLE',
            )

    def net_worth(self):
        logger.info('--------------')
        logger.info('BENS E DIREITOS')
        logger.info('Grupo 3 - Participações societárias')
        logger.info('Código 1 - Ações (inclusive as listadas em bolsa)')
        for year in self.stocks:
            logger.info(
                '%s - %s ACOES - PRECO MEDIO %s',
                year.stock,
                format_quantity(year.accumulated_quantity()),
                round(year.accumulated_average(), 5),
            )

            logger.info(
                'Situação em 31/12/%s %s, Situação em 31/12/%s %s',
                year.year - 1,
                round(year.previous_total, 2),
                year.year,
                round(year.position_total(), 2),
            )

    def profit(self):
        logger.info('--------------')
        logger.info('RENDIMENTOS ISENTOS E NÃO TRIBUTÁVEIS')
        logger.info(
            'Código 20 - Ganhos líquidos em operações no mercado à vista de '
            'ações negociadas em bolsa de valores nas alienações realizadas até '
            'R$ 20.000,00 em cada mês, para o conjuto de ações'
        )
        tax_free = sum(month.exempt_profit for month in self.summary)
        logger.info('Valor %s', round(tax_free, 2))
        return tax_free

    def losses(self):
        logger.info('--------------')
        logger.info(
            'RENDA VARIÁVEL - GANHOS LÍQUIDOS OU PERDAS EM OPERAÇÕES COMUNS/DAY-'
            'TRADE - TITULAR'
        )
        logger.info(
            'Exempt gains (sales up to R$ 20.000,00) are not informed here, only '
            'in Rendimentos Isentos'
        )
        logger.info(
            'Prejuízo a compensar do ano anterior %s', round(self.previous_loss, 2)
        )
        loss_to_compensate = self.previous_loss
        pending_darf = 0.0
        # IRRF withheld and not deducted yet
        irrf_credit = 0.0
        results = []
        for month in self.summary:
            declared = month.declared_result
            results.append(declared)
            line = f'{month_name[month.month]} Mercado à Vista {round(declared, 2)}'
            irrf = month.sales * IRRF_RATE
            if irrf > MINIMUM_IRRF:
                irrf_credit += irrf
                line += f' | IRRF retido {round(irrf, 2)}'
            if declared < 0.0:
                loss_to_compensate += -declared
            elif declared > 0.0:
                compensated = min(loss_to_compensate, declared)
                loss_to_compensate -= compensated
                tax = (declared - compensated) * TAX_RATE
                deducted = min(irrf_credit, tax)
                irrf_credit -= deducted
                pending_darf += tax - deducted
                line += (
                    f' | prejuízo compensado {round(compensated, 2)}, IR '
                    f'{round(tax, 2)}, IRRF deduzido {round(deducted, 2)}'
                )
                if round(pending_darf, 2) >= MINIMUM_DARF:
                    line += f', DARF 6015 a pagar {round(pending_darf, 2)}'
                    pending_darf = 0.0
            logger.info(line)
        if pending_darf:
            logger.info('DARF below R$ 10,00 not paid yet: %s', round(pending_darf, 2))
        if irrf_credit:
            logger.info(
                'IRRF not deducted in %s (deduct it in the Declaração de Ajuste): %s',
                self.year,
                round(irrf_credit, 2),
            )
        logger.info('Prejuízo a compensar em 31/12 %s', round(loss_to_compensate, 2))
        return results, loss_to_compensate
