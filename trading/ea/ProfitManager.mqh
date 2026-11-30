
#ifndef GOLD_PROFIT_MANAGER
#define GOLD_PROFIT_MANAGER

#include "BasketManager.mqh"

// ============================================================
// GOLD SCALPER AI - PROFIT MANAGER
// ============================================================
// Basket profit is calculated for monitoring and telemetry.
//
// Individual positions are managed by CPositionManager.
//
// IMPORTANT:
// - No automatic basket-profit closure.
// - No interference with individual position management.
// - Broker-confirmed position data remains authoritative.
// - Basket reporting must never block or modify entries.
// ============================================================

class CProfitManager
{
private:

   CBasketManager basket;

   bool ValidNumber(double value)
   {
      return MathIsValidNumber(value);
   }

public:

   // Return combined floating profit for reporting.
   //
   // BasketManager remains responsible for calculating
   // the combined broker-position profit.
   double BasketProfit(
      string symbol,
      long magic
   )
   {
      if(symbol == "")
         return 0.0;

      double profit =
         basket.Profit(symbol, magic);

      if(!ValidNumber(profit))
         return 0.0;

      return profit;
   }

   // Retained for compatibility with existing callers.
   //
   // Automatic basket-profit closure is intentionally
   // disabled. Individual positions remain under the
   // control of CPositionManager.
   bool TargetReached(
      double profit,
      double target
   )
   {
      return false;
   }
};

#endif
