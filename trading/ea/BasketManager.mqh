
#ifndef GOLD_BASKET_MANAGER
#define GOLD_BASKET_MANAGER

// ============================================================
// GOLD SCALPER AI - BASKET REPORTING
// ============================================================
// Calculates combined floating profit and reports targets.
// Never closes, modifies or manages positions.
// ============================================================

class CBasketManager
{
private:

   bool ValidNumber(double value)
   {
      return (
         MathIsValidNumber(value) &&
         value < DBL_MAX &&
         value > -DBL_MAX
      );
   }

public:

   double Profit(string symbol, long magic)
   {
      if(symbol == "")
         return 0.0;

      double total = 0.0;

      for(int i = PositionsTotal()-1; i >= 0; i--)
      {
         ulong ticket = PositionGetTicket(i);

         if(ticket == 0)
            continue;

         if(!PositionSelectByTicket(ticket))
            continue;

         if(PositionGetString(POSITION_SYMBOL) != symbol)
            continue;

         if(PositionGetInteger(POSITION_MAGIC) != magic)
            continue;

         double profit =
            PositionGetDouble(POSITION_PROFIT);

         double swap =
            PositionGetDouble(POSITION_SWAP);

         if(!ValidNumber(profit) || !ValidNumber(swap))
            continue;

         double positionProfit = profit + swap;

         if(!ValidNumber(positionProfit))
            continue;

         total += positionProfit;

         if(!ValidNumber(total))
            return 0.0;
      }

      return total;
   }

   // Original equity-based reporting targets.
   // These values do not trigger automatic closure.
   double TargetForEquity(double equity)
   {
      if(!ValidNumber(equity) || equity < 0.0)
         return 0.0;

      if(equity < 4.0)       return 0.35;
      if(equity < 10.0)      return 0.50;
      if(equity < 25.0)      return 1.00;
      if(equity < 50.0)      return 2.00;
      if(equity < 100.0)     return 4.00;
      if(equity < 250.0)     return 8.00;
      if(equity < 500.0)     return 15.00;
      if(equity < 1000.0)    return 30.00;
      if(equity < 2000.0)    return 60.00;
      if(equity < 5000.0)    return 120.00;
      if(equity < 10000.0)   return 250.00;
      if(equity < 25000.0)   return 600.00;

      return 1500.00;
   }

   // Reporting compatibility only.
   bool TargetReached(double profit, double target)
   {
      if(!ValidNumber(profit) ||
         !ValidNumber(target) ||
         target <= 0.0)
         return false;

      return profit >= target;
   }

   bool HasOpenPositions(string symbol, long magic)
   {
      if(symbol == "")
         return false;

      for(int i = PositionsTotal()-1; i >= 0; i--)
      {
         ulong ticket = PositionGetTicket(i);

         if(ticket == 0)
            continue;

         if(!PositionSelectByTicket(ticket))
            continue;

         if(
            PositionGetString(POSITION_SYMBOL) == symbol &&
            PositionGetInteger(POSITION_MAGIC) == magic
         )
         {
            return true;
         }
      }

      return false;
   }
};

#endif
