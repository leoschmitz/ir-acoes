#!/usr/bin/env python3
import argparse
import logging

logging.basicConfig(
    format='%(asctime)s [%(levelname)s](%(funcName)s:%(lineno)d) %(message)s',
    level=logging.DEBUG,
)

from taxes.file_handlers import load_b3_file
from taxes.file_handlers import load_events_file
from taxes.file_handlers import load_input_file
from taxes.file_handlers import save_output
from taxes.report import Report

logger = logging.getLogger(__name__)


def parse_args():
    parser = argparse.ArgumentParser(description='Imposto de renda - ações')
    parser.add_argument(
        '--prejuizo-anterior',
        type=float,
        default=0.0,
        help='prejuízo a compensar de anos anteriores (valor positivo)',
    )
    return parser.parse_args()


def run():
    args = parse_args()
    logger.info('Loading input files')
    prev_stocks = load_input_file('posicoes-iniciais.json')
    renames, events = load_events_file('eventos.json')
    current_stocks = load_b3_file()
    report = Report(
        prev_stocks,
        current_stocks,
        events=events,
        renames=renames,
        previous_loss=args.prejuizo_anterior,
    )
    # throws some debugging logs
    report.prepare()
    # prints 'Bens e Direitos'
    report.net_worth()
    # prints 'Rendimentos isentos e não tributáveis'
    report.profit()
    # prints 'Renda Variável - Ganhos Líquidos ou perdas em operações comuns/day-trade...'
    report.losses()

    save_output(report.stocks, report.year)


if __name__ == '__main__':
    run()
