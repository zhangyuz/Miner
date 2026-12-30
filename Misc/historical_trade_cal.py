#!/usr/bin/env python3
"""Stores the US trade calendar from 1962 on."""
from dataminer import TradeCalendarShovel
from detonator import make_db_connection

if __name__ == '__main__':
    make_db_connection()
    print(TradeCalendarShovel.get_instance().update_historical_us_trade_calendar('19620101', '20250712'))
