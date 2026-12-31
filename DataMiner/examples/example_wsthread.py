import time

from dataminer._live_quote_source import LiveQuoteSource

if __name__ == "__main__":
    source = LiveQuoteSource(print, {"AAPL", "TSLA", "MSFT"})
    source.start()
    time.sleep(10)
    source.follow({"TSLA"})
    time.sleep(10)
    source.stop()
