
#ifndef GOLD_RISK_MANAGER
#define GOLD_RISK_MANAGER

#include "MoneyManagement.mqh"

class CRiskManager
{
private:
   CMoneyManagement money;

   int VolumeDigits(string symbol)
   {
      double step = SymbolInfoDouble(symbol, SYMBOL_VOLUME_STEP);

      if(step <= 0.0)
         return 2;

      int digits = 0;

      while(digits < 8 &&
            MathAbs(step - NormalizeDouble(step, digits)) > 0.00000001)
      {
         digits++;
      }

      return digits;
   }

   double NormalizePriceDown(string symbol, double price)
   {
      double tickSize =
         SymbolInfoDouble(symbol, SYMBOL_TRADE_TICK_SIZE);

      double point =
         SymbolInfoDouble(symbol, SYMBOL_POINT);

      int digits =
         (int)SymbolInfoInteger(symbol, SYMBOL_DIGITS);

      if(tickSize <= 0.0)
         tickSize = point;

      if(tickSize <= 0.0 || price <= 0.0 ||
         !MathIsValidNumber(price))
         return 0.0;

      double units = MathFloor(price / tickSize + 0.000000001);

      return NormalizeDouble(units * tickSize, digits);
   }

   double NormalizePriceUp(string symbol, double price)
   {
      double tickSize =
         SymbolInfoDouble(symbol, SYMBOL_TRADE_TICK_SIZE);

      double point =
         SymbolInfoDouble(symbol, SYMBOL_POINT);

      int digits =
         (int)SymbolInfoInteger(symbol, SYMBOL_DIGITS);

      if(tickSize <= 0.0)
         tickSize = point;

      if(tickSize <= 0.0 || price <= 0.0 ||
         !MathIsValidNumber(price))
         return 0.0;

      double units = MathCeil(price / tickSize - 0.000000001);

      return NormalizeDouble(units * tickSize, digits);
   }

public:

   double BaseLot(double equity)
   {
      return money.BaseLot(equity);
   }

   int MaxPositions(double equity)
   {
      if(!MathIsValidNumber(equity) || equity <= 0.0)
         return 0;

      if(equity < 4.0)      return 2;
      if(equity < 10.0)     return 3;
      if(equity < 25.0)     return 5;
      if(equity < 50.0)     return 7;
      if(equity < 100.0)    return 9;
      if(equity < 250.0)    return 12;
      if(equity < 500.0)    return 14;
      if(equity < 1000.0)   return 16;

      return 18;
   }

   double VolumeForPosition(
      string symbol,
      double equity,
      int number
   )
   {
      return money.NormalizeVolume(
         symbol,
         BaseLot(equity)
      );
   }

   double NormalizeVolume(string symbol, double volume)
   {
      return money.NormalizeVolume(symbol, volume);
   }

   double FitVolumeToMargin(
      string symbol,
      ENUM_ORDER_TYPE side,
      double volume,
      double price,
      double freeMargin
   )
   {
      if(StringLen(symbol) <= 0)
         return 0.0;

      if(side != ORDER_TYPE_BUY && side != ORDER_TYPE_SELL)
         return 0.0;

      if(!MathIsValidNumber(volume) ||
         !MathIsValidNumber(price) ||
         !MathIsValidNumber(freeMargin) ||
         volume <= 0.0 ||
         price <= 0.0 ||
         freeMargin <= 0.0)
         return 0.0;

      double candidate = money.NormalizeVolume(symbol, volume);

      if(candidate <= 0.0)
         return 0.0;

      double step = SymbolInfoDouble(symbol, SYMBOL_VOLUME_STEP);
      double minimum = SymbolInfoDouble(symbol, SYMBOL_VOLUME_MIN);

      if(step <= 0.0 || minimum <= 0.0)
         return 0.0;

      int digits = VolumeDigits(symbol);

      long units = (long)MathFloor(candidate / step + 0.00000001);
      long minimumUnits =
         (long)MathCeil(minimum / step - 0.00000001);

      if(units < minimumUnits)
         return 0.0;

      for(long current = units;
          current >= minimumUnits;
          current--)
      {
         double testVolume =
            NormalizeDouble((double)current * step, digits);

         if(testVolume <= 0.0 ||
            testVolume > candidate + 0.00000001)
            continue;

         double requiredMargin = 0.0;

         if(!OrderCalcMargin(
               side,
               symbol,
               testVolume,
               price,
               requiredMargin))
            continue;

         if(!MathIsValidNumber(requiredMargin) ||
            requiredMargin < 0.0)
            continue;

         if(requiredMargin <= freeMargin)
            return testVolume;
      }

      return 0.0;
   }

   // Compatibility method: automatic percentage shutdown disabled.
   bool DrawdownExceeded(
      double equity,
      double balance,
      double limit
   )
   {
      return false;
   }

   bool BuildStops(
      string symbol,
      ENUM_ORDER_TYPE side,
      double entry,
      double volume,
      int confidence,
      double &sl,
      double &tp
   )
   {
      return BuildStops(
         symbol,
         side,
         entry,
         volume,
         confidence,
         0.0,
         0.0,
         1,
         sl,
         tp
      );
   }

   bool BuildStops(
      string symbol,
      ENUM_ORDER_TYPE side,
      double entry,
      double volume,
      int confidence,
      double spreadPips,
      double recentMovement,
      int positionNumber,
      double &sl,
      double &tp
   )
   {
      sl = 0.0;
      tp = 0.0;

      double point =
         SymbolInfoDouble(symbol, SYMBOL_POINT);

      if(StringLen(symbol) <= 0 ||
         point <= 0.0 ||
         entry <= 0.0 ||
         volume <= 0.0 ||
         !MathIsValidNumber(entry) ||
         !MathIsValidNumber(volume) ||
         !MathIsValidNumber(spreadPips) ||
         !MathIsValidNumber(recentMovement) ||
         spreadPips < 0.0 ||
         recentMovement < 0.0)
         return false;

      if(side != ORDER_TYPE_BUY && side != ORDER_TYPE_SELL)
         return false;

      if(positionNumber < 1)
         positionNumber = 1;

      double spreadUsd = spreadPips * 0.10;

      double movementMultiplier = 1.00;

      if(recentMovement > 0.50)
         movementMultiplier = 1.30;
      else if(recentMovement > 0.25)
         movementMultiplier = 1.15;
      else if(recentMovement > 0.10)
         movementMultiplier = 1.05;

      double confidenceMultiplier = 1.00;

      if(confidence >= 8)
         confidenceMultiplier = 1.15;
      else if(confidence >= 6)
         confidenceMultiplier = 1.08;
      else if(confidence <= 2)
         confidenceMultiplier = 0.90;

      double positionAdjustment =
         (double)(positionNumber - 1) * 0.08;

      double slDistance =
         (2.00 + spreadUsd * 0.50 + positionAdjustment)
         * movementMultiplier;

      double tpDistance =
         (2.20 + spreadUsd * 0.30 + positionAdjustment)
         * movementMultiplier
         * confidenceMultiplier;

      slDistance = MathMax(
         1.50,
         MathMin(3.00, slDistance)
      );

      tpDistance = MathMax(
         1.80,
         MathMin(3.50, tpDistance)
      );

      tpDistance = MathMax(tpDistance, slDistance);

      long stopLevel =
         SymbolInfoInteger(symbol, SYMBOL_TRADE_STOPS_LEVEL);

      long freezeLevel =
         SymbolInfoInteger(symbol, SYMBOL_TRADE_FREEZE_LEVEL);

      double minimumDistance =
         ((double)MathMax(stopLevel, freezeLevel) + 2.0)
         * point;

      slDistance = MathMax(slDistance, minimumDistance);
      tpDistance = MathMax(tpDistance, minimumDistance);

      if(side == ORDER_TYPE_BUY)
      {
         sl = NormalizePriceDown(symbol, entry - slDistance);
         tp = NormalizePriceUp(symbol, entry + tpDistance);

         return (
            sl > 0.0 &&
            tp > 0.0 &&
            sl < entry &&
            tp > entry
         );
      }

      if(side == ORDER_TYPE_SELL)
      {
         sl = NormalizePriceUp(symbol, entry + slDistance);
         tp = NormalizePriceDown(symbol, entry - tpDistance);

         return (
            sl > 0.0 &&
            tp > 0.0 &&
            sl > entry &&
            tp < entry
         );
      }

      return false;
   }
};

#endif
