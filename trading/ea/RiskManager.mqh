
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

      if(tickSize <= 0.0 || price <= 0.0)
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

      if(tickSize <= 0.0 || price <= 0.0)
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

   // Original equity-based lot tier preserved.
   // Intelligence, confidence and position count do not
   // increase the requested lot size.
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

   // Reduce volume only when necessary to fit available margin.
   // Never increase the requested volume to meet broker minimum.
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
      {
         return 0.0;
      }

      double step = 0.0;
      double minimum = 0.0;
      double maximum = 0.0;

      if(!SymbolInfoDouble(symbol, SYMBOL_VOLUME_STEP, step))
         return 0.0;

      if(!SymbolInfoDouble(symbol, SYMBOL_VOLUME_MIN, minimum))
         return 0.0;

      if(!SymbolInfoDouble(symbol, SYMBOL_VOLUME_MAX, maximum))
         return 0.0;

      if(!MathIsValidNumber(step) ||
         !MathIsValidNumber(minimum) ||
         !MathIsValidNumber(maximum) ||
         step <= 0.0 ||
         minimum <= 0.0 ||
         maximum < minimum)
      {
         return 0.0;
      }

      long minimumUnits =
         (long)MathCeil(minimum / step - 0.00000001);

      long maximumUnits =
         (long)MathFloor(maximum / step + 0.00000001);

      if(minimumUnits <= 0 || maximumUnits < minimumUnits)
         return 0.0;

      // Floor requested volume to a valid broker step.
      long requestedUnits =
         (long)MathFloor(volume / step + 0.00000001);

      if(requestedUnits < minimumUnits)
         return 0.0;

      if(requestedUnits > maximumUnits)
         requestedUnits = maximumUnits;

      int digits = VolumeDigits(symbol);

      // Test the requested volume, then reduce by broker steps
      // until a valid margin requirement is found.
      for(long units = requestedUnits;
          units >= minimumUnits;
          units--)
      {
         double candidate =
            NormalizeDouble((double)units * step, digits);

         if(candidate < minimum - 0.00000001 ||
            candidate > maximum + 0.00000001 ||
            candidate > volume + 0.00000001)
         {
            continue;
         }

         double requiredMargin = 0.0;

         if(!OrderCalcMargin(
               side,
               symbol,
               candidate,
               price,
               requiredMargin
            ))
         {
            continue;
         }

         if(!MathIsValidNumber(requiredMargin) ||
            requiredMargin <= 0.0)
         {
            continue;
         }

         if(requiredMargin <= freeMargin)
            return candidate;
      }

      return 0.0;
   }

   bool DrawdownExceeded(
      double equity,
      double balance,
      double limit
   )
   {
      if(!MathIsValidNumber(equity) ||
         !MathIsValidNumber(balance) ||
         !MathIsValidNumber(limit) ||
         balance <= 0.0 ||
         limit <= 0.0)
      {
         return false;
      }

      double drawdown =
         ((balance - equity) / balance) * 100.0;

      return drawdown >= limit;
   }

   // Compatibility overload for existing callers.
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

   // Original dynamic TP/SL distance calculations preserved.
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

      int digits =
         (int)SymbolInfoInteger(symbol, SYMBOL_DIGITS);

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
      {
         return false;
      }

      if(side != ORDER_TYPE_BUY && side != ORDER_TYPE_SELL)
         return false;

      if(positionNumber < 1)
         positionNumber = 1;

      // Original spread conversion.
      double spreadUsd = spreadPips * 0.10;

      // Original movement multiplier.
      double movementMultiplier = 1.00;

      if(recentMovement > 0.50)
         movementMultiplier = 1.30;
      else if(recentMovement > 0.25)
         movementMultiplier = 1.15;
      else if(recentMovement > 0.10)
         movementMultiplier = 1.05;

      // Original confidence multiplier.
      double confidenceMultiplier = 1.00;

      if(confidence >= 8)
         confidenceMultiplier = 1.15;
      else if(confidence >= 6)
         confidenceMultiplier = 1.08;
      else if(confidence <= 2)
         confidenceMultiplier = 0.90;

      // Original position-number adjustment.
      double positionAdjustment =
         (double)(positionNumber - 1) * 0.08;

      // Original stop-loss distance.
      double slDistance =
         (2.00 + spreadUsd * 0.50 + positionAdjustment)
         * movementMultiplier;

      // Original take-profit distance.
      double tpDistance =
         (2.20 + spreadUsd * 0.30 + positionAdjustment)
         * movementMultiplier
         * confidenceMultiplier;

      // Original SL boundaries.
      slDistance = MathMax(
         1.50,
         MathMin(3.00, slDistance)
      );

      // Original TP boundaries.
      tpDistance = MathMax(
         1.80,
         MathMin(3.50, tpDistance)
      );

      // Original rule: TP must be at least as far as SL.
      tpDistance = MathMax(tpDistance, slDistance);

      // Broker minimum stop distance.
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
         // BUY SL rounds downward; BUY TP rounds upward.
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
         // SELL SL rounds upward; SELL TP rounds downward.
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
