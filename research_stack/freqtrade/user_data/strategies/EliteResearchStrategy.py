"""Freqtrade dry-run research strategy. Not connected to the production signal gate."""
from pandas import DataFrame
import talib.abstract as ta
from freqtrade.strategy import IStrategy


class EliteResearchStrategy(IStrategy):
    INTERFACE_VERSION = 3
    can_short = True
    timeframe = "15m"
    startup_candle_count = 60
    process_only_new_candles = True
    minimal_roi = {"0": 0.03}
    stoploss = -0.015
    trailing_stop = False
    use_exit_signal = True
    exit_profit_only = False
    ignore_roi_if_entry_signal = False

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["ema20"] = ta.EMA(dataframe, timeperiod=20)
        dataframe["ema50"] = ta.EMA(dataframe, timeperiod=50)
        dataframe["rsi"] = ta.RSI(dataframe, timeperiod=14)
        dataframe["atr"] = ta.ATR(dataframe, timeperiod=14)
        dataframe["volume_mean"] = dataframe["volume"].rolling(20).mean()
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        liquid = dataframe["volume"] > dataframe["volume_mean"] * 1.05
        long_cond = (dataframe["close"] > dataframe["ema20"]) & (dataframe["ema20"] > dataframe["ema50"]) & dataframe["rsi"].between(52, 68) & liquid
        short_cond = (dataframe["close"] < dataframe["ema20"]) & (dataframe["ema20"] < dataframe["ema50"]) & dataframe["rsi"].between(32, 48) & liquid
        dataframe.loc[long_cond, ["enter_long", "enter_tag"]] = (1, "trend_volume_long")
        dataframe.loc[short_cond, ["enter_short", "enter_tag"]] = (1, "trend_volume_short")
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe.loc[(dataframe["close"] < dataframe["ema20"]) | (dataframe["rsi"] < 48), "exit_long"] = 1
        dataframe.loc[(dataframe["close"] > dataframe["ema20"]) | (dataframe["rsi"] > 52), "exit_short"] = 1
        return dataframe
