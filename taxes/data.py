import logging
from calendar import month_name
from dataclasses import dataclass
from datetime import date as date_type
from typing import Optional

logger = logging.getLogger(__name__)

# monthly sales ("alienações") up to this value are exempt, for all stocks together
EXEMPTION_LIMIT = 20000.00
# quantities below this are treated as zero (float noise from fractions/splits)
EPSILON = 1e-6
# price jump between trades, while holding the stock, that looks like a split or
# bonificação missing in eventos.json (a 30% bonus is a 1.3 ratio)
SUSPICIOUS_PRICE_RATIO = 1.25


class DayTradeError(ValueError):
    """Buy and sell of the same stock on the same day: not supported"""


class OversellError(ValueError):
    """Selling more shares than the position holds"""


@dataclass
class Operation:
    stock: str
    quantity: float
    price: float
    date: date_type
    # the "Valor" column from B3: the real traded amount. Preço is a rounded
    # average, so price * quantity can be off by some cents.
    value: Optional[float] = None

    @property
    def total(self):
        if self.value is not None:
            return round(self.value, 2)
        return round(self.price * self.quantity, 6)


class Buy(Operation):
    """Buy op"""


class Sell(Operation):
    """Sell op"""


class FractionAuction(Sell):
    """Leilão de frações: B3 sells the fractions left by a corporate event.

    It is a sale (counts for the exemption and the result) but it is not a
    trade made by the investor, so it is never day trade.
    """


@dataclass
class Split:
    """Desdobramento (factor > 1) or grupamento (factor < 1). Cost is unchanged.

    adjusted_history: B3 already shows the trades before the event with
    adjusted quantity/price, so only the opening position must be adjusted.
    """

    stock: str
    date: date_type
    factor: float
    adjusted_history: bool = False


@dataclass
class Bonus:
    """Bonificação: new shares (fractions included) at the declared unit cost.

    Give either quantity (shares received) or percent (of the position held on
    the ex-date).
    """

    stock: str
    date: date_type
    unit_cost: float
    quantity: Optional[float] = None
    percent: Optional[float] = None


def is_zero(quantity):
    return abs(quantity) < EPSILON


class MonthlyBucket:
    def __init__(self):
        self.ops = []

    def __len__(self):
        return len(self.ops)

    def add(self, op):
        if self.ops:
            kind = Buy if isinstance(self.ops[0], Buy) else Sell
            assert isinstance(op, kind)

        self.ops.append(op)

    @property
    def total(self):
        sum_ = 0.0
        for op in self.ops:
            sum_ += op.total
        return sum_

    @property
    def quantity(self):
        sum_ = 0
        for op in self.ops:
            sum_ += op.quantity
        return sum_


class MonthOperations:
    def __init__(self, month: int):
        self.month = month
        self.loss = 0.0
        self.profit = 0.0
        self.buy = MonthlyBucket()
        self.sell = MonthlyBucket()

    @property
    def result(self):
        return self.loss + self.profit

    @property
    def has_loss(self):
        return self.result < 0.0

    def add(self, op):
        if isinstance(op, Buy):
            self.buy.add(op)
        elif isinstance(op, Sell):
            self.sell.add(op)
        else:
            raise TypeError('Only buy or sell allowed')


class YearOperations:
    def __init__(self, stock, year, previous_year, operations, events=()):
        self.stock = stock
        self.year = year
        self.accum_loss = 0.0
        # sum of this stock's positive monthly results. Whether they are tax free
        # depends on the sales of ALL stocks in the month (see Report)
        self.tax_free_profit = 0.0
        self.operation_results = [0.0] * 12
        self.months = [MonthOperations(month=i) for i in range(1, 13)]
        self.events = list(events)

        self.previous_total = 0.0
        self.previous_quantity = 0
        if previous_year:
            self.previous_total = previous_year['total']
            self.previous_quantity = previous_year['quantidade']

        for operation in operations:
            if operation.date.year != year:
                raise ValueError(f'{operation} is not from {year}')
            self.months[operation.date.month - 1].add(operation)

        for event in self.events:
            if event.date.year != year:
                raise ValueError(f'{event} is not from {year}')

        self._check_day_trade(operations)
        self._simulate(operations)

    def _check_day_trade(self, operations):
        buy_days = {op.date for op in operations if isinstance(op, Buy)}
        sell_days = {
            op.date
            for op in operations
            if isinstance(op, Sell) and not isinstance(op, FractionAuction)
        }
        same_day = sorted(buy_days & sell_days)
        if same_day:
            raise DayTradeError(
                f'{self.stock}: buy and sell on the same day {same_day} is day '
                'trade (20% tax, no exemption) and is not supported'
            )

    def _timeline(self, operations):
        # on the same date events go first: trades on the ex-date are already
        # quoted after the event. Buys and sells never share a date (day trade).
        start = date_type(self.year, 1, 1)
        items = []
        for event in self.events:
            when = start if getattr(event, 'adjusted_history', False) else event.date
            items.append((when, 0, event))
        for op in operations:
            items.append((op.date, 1, op))
        items.sort(key=lambda item: (item[0], item[1]))
        return [(item[0], item[2]) for item in items]

    def _simulate(self, operations):
        """Walks the year in chronological order (weighted average cost).

        Fills the position at the end of each month and the result of each month.
        """
        quantity = self.previous_quantity
        total = self.previous_total
        # index 0 is the previous year position, index N the end of month N
        self._quantities = [quantity]
        self._totals = [total]
        self._results = [0.0] * 12

        timeline = self._timeline(operations)
        last_trade = None
        index = 0
        for month in range(1, 13):
            while index < len(timeline) and timeline[index][0].month == month:
                item = timeline[index][1]
                index += 1
                # a leilão de frações price is not a market quote (and may be zero)
                if isinstance(item, (Buy, Sell)) and not isinstance(
                    item, FractionAuction
                ):
                    self._warn_price_jump(last_trade, item)
                    last_trade = item
                if isinstance(item, Buy):
                    quantity += item.quantity
                    total += item.total
                elif isinstance(item, Sell):
                    if item.quantity > quantity + EPSILON:
                        raise OversellError(
                            f'{self.stock}: selling {item.quantity} on {item.date} '
                            f'but the position is {quantity}. Missing an initial '
                            'position, a buy or a corporate event (eventos.json)?'
                        )
                    cost = total / quantity * item.quantity
                    self._results[month - 1] += item.total - cost
                    quantity -= item.quantity
                    total -= cost
                elif isinstance(item, Split):
                    # with adjusted history, shares bought during the year before
                    # the ex-date are already adjusted: no opening position is fine
                    bought_before = item.adjusted_history and any(
                        op.date < item.date for op in operations
                    )
                    if is_zero(quantity) and not bought_before:
                        logger.warning(
                            '%s split on %s but there is no position: wrong ticker '
                            'in eventos.json?',
                            self.stock,
                            item.date,
                        )
                    quantity *= item.factor
                    logger.info('%s split x%s -> %s', self.stock, item.factor, quantity)
                elif isinstance(item, Bonus):
                    if is_zero(quantity):
                        raise ValueError(
                            f'{self.stock}: bonificação on {item.date} but there is '
                            'no position. Wrong ticker or date in eventos.json?'
                        )
                    received = item.quantity
                    if received is None:
                        received = quantity * item.percent / 100.0
                    quantity += received
                    total += received * item.unit_cost
                    logger.info(
                        '%s bonus %s shares at %s', self.stock, received, item.unit_cost
                    )
                else:
                    raise TypeError(f'Unknown operation {item}')

                if is_zero(quantity):
                    quantity = 0
                    total = 0.0
                    last_trade = None

            self._quantities.append(quantity)
            self._totals.append(total)

        if index != len(timeline):
            raise RuntimeError(f'{self.stock}: operations left unprocessed')

    def _warn_price_jump(self, previous, current):
        if previous is None or self.events:
            return
        prices = (previous.price, current.price)
        if min(prices) <= 0:
            return
        if max(prices) / min(prices) > SUSPICIOUS_PRICE_RATIO:
            logger.warning(
                '%s price went from %s (%s) to %s (%s) while holding it: '
                'split/bonificação missing in eventos.json?',
                self.stock,
                previous.price,
                previous.date,
                current.price,
                current.date,
            )

    def calculate_loss_or_profit(self):
        for month_number, month in enumerate(self.months):
            result = self._results[month_number]
            if not month.sell.quantity:
                continue

            logger.info(
                'On %s sell quantity %s remains %s, sold total %s result %s',
                month_name[month_number + 1],
                month.sell.quantity,
                self.accumulated_quantity(month=month_number + 1),
                round(month.sell.total, 5),
                round(result, 5),
            )
            month.loss = month.profit = 0.0
            if result < 0.0:
                month.loss = result
            else:
                month.profit = result
            self.operation_results[month_number] = result

        self.accum_loss = sum(m.loss for m in self.months)
        self.tax_free_profit = sum(m.profit for m in self.months)
        logger.info('Profit: %s, loss: %s', self.tax_free_profit, self.accum_loss)

    def accumulated_total(self, operation_type, month=12):
        sum_ = self.previous_total if operation_type == 'BUY' else 0.0
        for month_ops in self.months[:month]:
            if operation_type == 'BUY':
                sum_ += month_ops.buy.total
            else:
                sum_ += month_ops.sell.total
        return sum_

    def accumulated_quantity(self, operation_type='', month=12):
        if not operation_type:
            # position at the end of the month (month=0: previous year)
            return self._quantities[month]

        sum_ = self.previous_quantity if operation_type == 'BUY' else 0
        for month_ops in self.months[:month]:
            if operation_type == 'BUY':
                sum_ += month_ops.buy.quantity
            elif operation_type == 'SELL':
                sum_ += month_ops.sell.quantity
        return sum_

    def position_total(self, month=12):
        """Cost of the position at the end of the month (month=0: previous year)"""
        return self._totals[month]

    def accumulated_average(self, operation_type='', month=12):
        if operation_type in ('BUY', 'SELL'):
            quantity = self.accumulated_quantity(
                operation_type=operation_type, month=month
            )
            if not quantity:
                return 0.0
            return self.accumulated_total(operation_type, month=month) / quantity

        quantity = self._quantities[month]
        if is_zero(quantity):
            return 0.0
        return self._totals[month] / quantity
