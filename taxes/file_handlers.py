import json
import logging
import math
import os
import re
import sys
from datetime import datetime
from enum import IntEnum

from openpyxl import load_workbook

from taxes.data import Bonus
from taxes.data import Buy
from taxes.data import FractionAuction
from taxes.data import Sell
from taxes.data import Split

logger = logging.getLogger(__name__)

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# preco-medio is saved with 9 decimals and total with 2
TOTAL_TOLERANCE = 0.05
# B3 "Valor" vs Quantidade * Preço: Preço is the average of the executions rounded
# to cents, so the difference grows with the quantity (up to R$ 0,005 per share)
VALUE_TOLERANCE = 1.0
PRICE_ROUNDING = 0.005

ACCEPTED_MARKETS = ('MERCADO À VISTA', 'MERCADO FRACIONÁRIO')
FRACTIONAL_TICKER = re.compile(r'^([A-Z0-9]{4}\d{1,2})F$')


class InputError(ValueError):
    """Invalid user input file"""


def root_path(filename):
    return os.path.join(ROOT_DIR, filename)


def _is_number(value):
    # json.loads accepts NaN and Infinity, which would poison every total
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def validate_positions(stocks, filename='input'):
    if not isinstance(stocks, dict):
        raise InputError(f'{filename} must be an object: {{"TICKER": {{...}}}}')
    for stock, details in stocks.items():
        logger.info('Checking %s...', stock)
        if not isinstance(details, dict):
            raise InputError(f'{filename}: {stock} must be an object')
        for key in ('total', 'quantidade'):
            if not _is_number(details.get(key)):
                raise InputError(f'{filename}: {stock} needs a numeric "{key}"')
        if details['quantidade'] < 0 or details['total'] < 0:
            raise InputError(f'{filename}: {stock} has a negative value')
        if details['quantidade'] == 0 and details['total']:
            raise InputError(f'{filename}: {stock} has total but no quantity')

        average = details.get('preco-medio')
        if average is not None:
            if not _is_number(average):
                raise InputError(f'{filename}: {stock} "preco-medio" must be a number')
            expected = details['quantidade'] * average
            if abs(expected - details['total']) > TOTAL_TOLERANCE:
                raise InputError(
                    f'{filename}: {stock} total {details["total"]} does not match '
                    f'quantidade * preco-medio = {round(expected, 2)}'
                )


def load_input_file(filename):
    path = root_path(filename)
    if not os.path.exists(path):
        logger.error('Missing %s', path)
        sys.exit(1)

    with open(path, encoding='utf-8') as file:
        try:
            stocks = json.loads(file.read())
        except json.JSONDecodeError as error:
            logger.error(
                'Invalid json file %s (%s). Fix it and then retry.', path, error
            )
            sys.exit(1)

    validate_positions(stocks, filename)
    logger.info('...all good!')
    return normalize_positions(stocks, filename)


def normalize_positions(stocks, filename='input'):
    """Same ticker spelling as the B3 sheet (petr4 / PETR4F -> PETR4)"""
    normalized = {}
    for stock, details in stocks.items():
        code = normalize_ticker(stock)
        if code in normalized:
            raise InputError(f'{filename}: {code} appears more than once')
        normalized[code] = details
    return normalized


def _parse_date(value):
    if isinstance(value, str):
        return datetime.strptime(value, '%Y-%m-%d').date()
    raise InputError(f'Invalid date {value!r}, use YYYY-MM-DD')


# fields each event type reads; anything else is ignored, so a typo in an optional
# field (historico_ajustado) would silently change the result: warn about it
EVENT_FIELDS = {
    'desdobramento': {'fator', 'historico-ajustado'},
    'grupamento': {'fator', 'historico-ajustado'},
    'bonificacao': {'quantidade', 'percentual', 'custo-unitario'},
    'leilao-fracao': {'quantidade', 'valor'},
    'mudanca-codigo': {'novo-codigo'},
}
COMMON_EVENT_FIELDS = {'tipo', 'data', 'codigo', 'observacao'}


def _warn_unknown_fields(raw):
    known = COMMON_EVENT_FIELDS | EVENT_FIELDS.get(raw.get('tipo'), set())
    unknown = sorted(set(raw) - known)
    if unknown:
        logger.warning('Ignoring unknown field(s) %s in event %s', unknown, raw)


def parse_events(raw_events):
    """Returns (renames, events) where renames is a list of (date, old, new)"""
    if not isinstance(raw_events, list):
        raise InputError('eventos.json must be a list of events')
    renames = []
    events = []
    for raw in raw_events:
        if not isinstance(raw, dict):
            raise InputError(f'Invalid event {raw!r}')
        kind = raw.get('tipo')
        when = _parse_date(raw.get('data'))
        stock = raw.get('codigo')
        if not isinstance(stock, str) or not stock.strip():
            raise InputError(f'Event without "codigo": {raw}')
        stock = normalize_ticker(stock)
        _warn_unknown_fields(raw)

        if kind in ('desdobramento', 'grupamento'):
            factor = raw.get('fator')
            if not _is_number(factor) or factor <= 0:
                raise InputError(f'Event needs a positive "fator": {raw}')
            # 1:2 desdobramento -> 2; 10:1 grupamento -> 0.1
            if (kind == 'desdobramento') != (factor > 1) or factor == 1:
                raise InputError(
                    f'"fator" is new shares per old share: > 1 for desdobramento, '
                    f'< 1 for grupamento (10:1 -> 0.1): {raw}'
                )
            adjusted = raw.get('historico-ajustado', False)
            # bool('false') is True: only accept a real JSON boolean
            if not isinstance(adjusted, bool):
                raise InputError(f'"historico-ajustado" must be true or false: {raw}')
            events.append(Split(stock, when, factor, adjusted))
        elif kind == 'bonificacao':
            quantity = raw.get('quantidade')
            percent = raw.get('percentual')
            if (quantity is None) == (percent is None):
                raise InputError(f'Use "quantidade" or "percentual": {raw}')
            amount = quantity if percent is None else percent
            if not _is_number(amount) or amount <= 0:
                raise InputError(f'"quantidade"/"percentual" must be positive: {raw}')
            unit_cost = raw.get('custo-unitario')
            if not _is_number(unit_cost) or unit_cost < 0:
                raise InputError(f'Event needs a numeric "custo-unitario": {raw}')
            events.append(Bonus(stock, when, raw['custo-unitario'], quantity, percent))
        elif kind == 'leilao-fracao':
            quantity = raw.get('quantidade')
            value = raw.get('valor')
            if (
                not _is_number(quantity)
                or not _is_number(value)
                or quantity <= 0
                or value < 0
            ):
                raise InputError(f'Event needs "quantidade" and "valor": {raw}')
            events.append(
                FractionAuction(stock, quantity, value / quantity, when, value)
            )
        elif kind == 'mudanca-codigo':
            new = raw.get('novo-codigo')
            if not isinstance(new, str) or not new.strip():
                raise InputError(f'Event needs "novo-codigo": {raw}')
            new = normalize_ticker(new)
            if new == stock:
                raise InputError(f'"novo-codigo" is the same ticker: {raw}')
            renames.append((when, stock, new))
        else:
            raise InputError(f'Unknown event type {kind!r}: {raw}')
    return renames, events


def load_events_file(filename='eventos.json'):
    path = root_path(filename)
    if not os.path.exists(path):
        logger.info('No %s, no corporate events', filename)
        return [], []
    with open(path, encoding='utf-8') as file:
        try:
            raw_events = json.loads(file.read())
        except json.JSONDecodeError as error:
            raise InputError(f'Invalid json file {path} ({error})') from error
    return parse_events(raw_events)


class col(IntEnum):
    date = 0
    type_ = 1
    market = 2
    code = 5
    quantity = 6
    price = 7
    total = 8


def _whole_quantity(value, row):
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise InputError(f'Invalid quantity {value!r} in {row}')
    return value


def normalize_ticker(code):
    """Fractional market tickers (PETR4F) are the same stock as PETR4"""
    code = code.strip().upper()
    match = FRACTIONAL_TICKER.match(code)
    return match.group(1) if match else code


def _parse_b3_file(filename):
    logger.info('parsing %s', filename)
    workbook = load_workbook(filename)

    worksheet = workbook['Negociação']
    rows = iter(worksheet.rows)
    titles = [title.value for title in next(rows)]
    logger.info('Loading -> %s', ', '.join(str(title) for title in titles))

    assert 'Data do Negócio' == titles[col.date]
    assert 'Tipo de Movimentação' == titles[col.type_]
    assert 'Mercado' == titles[col.market]
    assert 'Código de Negociação' == titles[col.code]
    assert 'Quantidade' == titles[col.quantity]
    assert 'Preço' == titles[col.price]
    assert 'Valor' == titles[col.total]

    year = 0
    stocks = {}
    for row in rows:
        row = [cell.value for cell in row]
        if all(value is None or value == '' for value in row):
            continue
        logger.debug(row)

        op_type = str(row[col.type_]).strip().upper()
        if op_type not in ('VENDA', 'COMPRA'):
            raise InputError(f'Unknown operation type in {row}')

        market = str(row[col.market]).strip().upper()
        if market not in ACCEPTED_MARKETS:
            raise InputError(f'Only stocks on the spot market are supported: {row}')

        date = row[col.date]
        if isinstance(date, str):
            date = datetime.strptime(date.strip(), '%d/%m/%Y').date()
        else:
            # a date typed/edited in Excel: B3 exports dd/mm/yyyy text
            date = date.date()
            logger.warning('Row with an Excel date (edited by hand?): %s', row)
        if date.weekday() >= 5:
            logger.warning('Operation on a weekend, please check: %s', row)
        # validate there is a single year in the Excel sheet
        if not year:
            year = date.year
        if year != date.year:
            raise InputError(f'More than one year in the sheet: {year} and {date}')

        quantity = _whole_quantity(row[col.quantity], row)
        price = float(row[col.price])
        value = float(row[col.total])
        code = normalize_ticker(row[col.code])

        operation_class = Buy if op_type == 'COMPRA' else Sell
        operation = operation_class(code, quantity, price, date, value)

        difference = abs(round(quantity * price, 2) - round(value, 2))
        if difference > 0.01:
            logger.debug(
                'Valor %s differs from quantity * price %s, using Valor',
                value,
                round(quantity * price, 2),
            )
        if difference > max(VALUE_TOLERANCE, quantity * PRICE_ROUNDING + 0.01):
            raise InputError(f'Valor does not match quantity * price in {row}')

        stocks.setdefault(operation.stock, []).append(operation)

    workbook.close()
    if not stocks:
        raise InputError(f'No operations in {filename}')
    return {year: stocks}


def load_b3_file(directory=ROOT_DIR):
    xlsx_filenames = []
    logger.info('Loading B3 file')
    for filename in os.listdir(directory):
        # ~$name.xlsx are Excel lock files
        if filename.endswith('.xlsx') and not filename.startswith('~$'):
            xlsx_filenames.append(filename)

    if len(xlsx_filenames) != 1:
        raise InputError(
            f'Expected exactly one .xlsx in {directory}, found {xlsx_filenames}'
        )

    return _parse_b3_file(os.path.join(directory, xlsx_filenames[0]))


def pretty_json(year: int, content: dict):
    dump_args = {
        'sort_keys': True,
        'indent': 4,
        'ensure_ascii': False,
    }
    path = root_path(f'posicoes-finais.{year}.json')
    with open(path, 'w', encoding='utf-8') as outfile:
        json.dump(content, outfile, **dump_args)
        outfile.write('\n')


def format_quantity(quantity):
    rounded = round(quantity, 6)
    return int(rounded) if float(rounded).is_integer() else rounded


def save_output(stocks, year):
    content = {}
    for stock in stocks:
        quantity = stock.accumulated_quantity()
        if not quantity:
            continue

        content[stock.stock] = {
            'total': round(stock.position_total(), 2),
            'preco-medio': round(stock.accumulated_average(), 9),
            'quantidade': format_quantity(quantity),
        }
    pretty_json(year, content)
