#ifndef GOLD_EXECUTION_MANAGER
#define GOLD_EXECUTION_MANAGER

class CExecutionManager
{
private:

   string initializedSymbol;

   bool ValidSide(ENUM_ORDER_TYPE side)
   {
      return (
         side == ORDER_TYPE_BUY ||
         side == ORDER_TYPE_SELL
      );
   }

   bool ValidPrice(double price)
   {
      return (
         MathIsValidNumber(price) &&
         price > 0.0 &&
         price < DBL_MAX
      );
   }

public:

   CExecutionManager()
   {
      initializedSymbol = "";
   }

   // =====================================================
   // INITIALIZATION
   // =====================================================

   void Init(string symbol)
   {
      initializedSymbol = symbol;

      if(symbol == "")
      {
         Print("ExecutionManager: empty symbol supplied.");
         return;
      }

      if(!SymbolSelect(symbol,true))
      {
         Print(
            "ExecutionManager: could not select symbol ",
            symbol,
            ". Error=",
            GetLastError()
         );
         return;
      }

      Print("ExecutionManager initialized for ",symbol);
   }

   void Release()
   {
      initializedSymbol = "";
   }

   // =====================================================
   // BROKER QUOTE VALIDATION
   // =====================================================

   bool QuoteAvailable(string symbol)
   {
      if(symbol == "")
         return false;

      if(!SymbolSelect(symbol,true))
         return false;

      MqlTick tick;

      if(!SymbolInfoTick(symbol,tick))
         return false;

      if(
         !ValidPrice(tick.bid) ||
         !ValidPrice(tick.ask)
      )
         return false;

      if(tick.ask < tick.bid)
         return false;

      if(tick.time <= 0)
         return false;

      return true;
   }

   // =====================================================
   // ORIGINAL ENTRY-COST CHECK
   // =====================================================

   bool EntryCostOK(
      string symbol,
      ENUM_ORDER_TYPE side,
      int confidence
   )
   {
      if(!ValidSide(side))
         return false;

      if(!QuoteAvailable(symbol))
         return false;

      // Keep the original strategy's confidence calculation.
      // Do not introduce spread ceilings or extra filters.
      // Market intelligence remains post-entry only.

      return true;
   }

   // =====================================================
   // EXECUTION READINESS
   // =====================================================

   bool Ready(string symbol)
   {
      if(symbol == "")
         return false;

      if(
         initializedSymbol != "" &&
         initializedSymbol != symbol
      )
         return false;

      return QuoteAvailable(symbol);
   }
};

#endif
