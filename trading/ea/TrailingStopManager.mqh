
#ifndef GOLD_TRAILING_STOP_MANAGER
#define GOLD_TRAILING_STOP_MANAGER

// ============================================================
// GOLD SCALPER AI - ADAPTIVE TRAILING STOP MANAGER
// ============================================================
// Calculates protective stop levels only.
// Does not send broker modification requests.
//
// The position supervisor remains responsible for deciding
// when a calculated stop should actually be applied.
// ============================================================

class CTrailingStopManager
{
private:

   bool ValidNumber(double value)
   {
      return MathIsValidNumber(value);
   }

   bool ValidPositive(double value)
   {
      return (
         ValidNumber(value) &&
         value > 0.0
      );
   }

   double Clamp(
      double value,
      double minimum,
      double maximum
   )
   {
      if(!ValidNumber(value) ||
         !ValidNumber(minimum) ||
         !ValidNumber(maximum) ||
         maximum < minimum)
      {
         return 0.0;
      }

      return MathMax(
         minimum,
         MathMin(maximum, value)
      );
   }

   double MinimumDistance(string symbol)
   {
      if(symbol == "")
         return 0.0;

      double point =
         SymbolInfoDouble(symbol, SYMBOL_POINT);

      if(!ValidPositive(point))
         return 0.0;

      long stops =
         SymbolInfoInteger(
            symbol,
            SYMBOL_TRADE_STOPS_LEVEL
         );

      long freeze =
         SymbolInfoInteger(
            symbol,
            SYMBOL_TRADE_FREEZE_LEVEL
         );

      if(stops < 0)
         stops = 0;

      if(freeze < 0)
         freeze = 0;

      return (MathMax(stops, freeze) + 2.0) * point;
   }

   double NormalizePrice(
      string symbol,
      double price
   )
   {
      if(symbol == "" || !ValidPositive(price))
         return 0.0;

      int digits =
         (int)SymbolInfoInteger(
            symbol,
            SYMBOL_DIGITS
         );

      if(digits < 0 || digits > 8)
         return 0.0;

      return NormalizeDouble(price, digits);
   }

   bool ValidDirection(ENUM_POSITION_TYPE direction)
   {
      return (
         direction == POSITION_TYPE_BUY ||
         direction == POSITION_TYPE_SELL
      );
   }

public:

   // Default adaptive trailing distance.
   double Distance(
      string symbol,
      double atr
   )
   {
      if(symbol == "" || !ValidPositive(atr))
         return 0.0;

      double distance = atr * 1.50;

      double minimum =
         MinimumDistance(symbol);

      if(minimum > 0.0)
         distance = MathMax(distance, minimum);

      if(!ValidPositive(distance))
         return 0.0;

      return distance;
   }

   // Adjust trailing distance to changing volatility.
   double AdaptiveDistance(
      string symbol,
      double atr,
      double volatilityRatio
   )
   {
      if(
         symbol == "" ||
         !ValidPositive(atr) ||
         !ValidPositive(volatilityRatio)
      )
      {
         return 0.0;
      }

      double multiplier = 1.50;

      if(volatilityRatio >= 1.80)
         multiplier = 2.00;
      else if(volatilityRatio >= 1.35)
         multiplier = 1.75;
      else if(volatilityRatio <= 0.65)
         multiplier = 1.15;
      else if(volatilityRatio <= 0.85)
         multiplier = 1.30;

      double distance = atr * multiplier;

      double minimum =
         MinimumDistance(symbol);

      if(minimum > 0.0)
         distance = MathMax(distance, minimum);

      if(!ValidPositive(distance))
         return 0.0;

      return distance;
   }

   // Calculate a candidate stop.
   // Never intentionally loosens an existing stop.
   double ImprovedStop(
      ENUM_POSITION_TYPE direction,
      double currentPrice,
      double currentSL,
      double distance,
      double point,
      int digits
   )
   {
      if(
         !ValidDirection(direction) ||
         !ValidPositive(currentPrice) ||
         !ValidPositive(distance) ||
         !ValidPositive(point) ||
         digits < 0 ||
         digits > 8 ||
         !ValidNumber(currentSL) ||
         currentSL < 0.0
      )
      {
         return 0.0;
      }

      double candidate = 0.0;

      if(direction == POSITION_TYPE_BUY)
      {
         candidate =
            currentPrice - distance;

         if(
            currentSL > 0.0 &&
            candidate <= currentSL + point
         )
         {
            return 0.0;
         }

         // A BUY stop must remain below the current price.
         if(candidate >= currentPrice)
            return 0.0;
      }
      else
      {
         candidate =
            currentPrice + distance;

         if(
            currentSL > 0.0 &&
            candidate >= currentSL - point
         )
         {
            return 0.0;
         }

         // A SELL stop must remain above the current price.
         if(candidate <= currentPrice)
            return 0.0;
      }

      candidate =
         NormalizeDouble(candidate, digits);

      if(!ValidPositive(candidate))
         return 0.0;

      return candidate;
   }

   // Calculate a breakeven protection level with a small
   // optional price cushion.
   double BreakevenStop(
      ENUM_POSITION_TYPE direction,
      double entryPrice,
      double cushion
   )
   {
      if(
         !ValidDirection(direction) ||
         !ValidPositive(entryPrice) ||
         !ValidNumber(cushion) ||
         cushion < 0.0
      )
      {
         return 0.0;
      }

      if(direction == POSITION_TYPE_BUY)
         return entryPrice + cushion;

      return entryPrice - cushion;
   }

   // Calculate a profit-locking level in price units.
   double ProfitLockStop(
      ENUM_POSITION_TYPE direction,
      double entryPrice,
      double initialRisk,
      double lockedR
   )
   {
      if(
         !ValidDirection(direction) ||
         !ValidPositive(entryPrice) ||
         !ValidPositive(initialRisk) ||
         !ValidNumber(lockedR) ||
         lockedR < 0.0
      )
      {
         return 0.0;
      }

      if(direction == POSITION_TYPE_BUY)
      {
         return entryPrice +
                initialRisk * lockedR;
      }

      return entryPrice -
             initialRisk * lockedR;
   }

   // Choose a more protective candidate without ever
   // moving an existing stop in the wrong direction.
   double SelectMoreProtectiveStop(
      ENUM_POSITION_TYPE direction,
      double existingSL,
      double candidateSL,
      int digits
   )
   {
      if(
         !ValidDirection(direction) ||
         !ValidNumber(existingSL) ||
         !ValidNumber(candidateSL) ||
         existingSL < 0.0 ||
         candidateSL < 0.0 ||
         digits < 0 ||
         digits > 8
      )
      {
         return existingSL;
      }

      if(candidateSL <= 0.0)
         return existingSL;

      if(existingSL <= 0.0)
         return NormalizeDouble(candidateSL, digits);

      if(direction == POSITION_TYPE_BUY)
      {
         return NormalizeDouble(
            MathMax(existingSL, candidateSL),
            digits
         );
      }

      return NormalizeDouble(
         MathMin(existingSL, candidateSL),
         digits
      );
   }
};

#endif
