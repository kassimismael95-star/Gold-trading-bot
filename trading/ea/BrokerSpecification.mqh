
#ifndef GOLD_BROKER_SPECIFICATION
#define GOLD_BROKER_SPECIFICATION

class CBrokerSpecification
{
private:

   int VolumePrecision(double step)
   {
      if(step <= 0.0)
         return 0;

      int precision = 0;

      while(precision < 8 &&
            MathAbs(step - NormalizeDouble(step, precision)) > 1e-8)
      {
         precision++;
      }

      return precision;
   }

   bool ValidSymbol(string symbol)
   {
      if(symbol == "")
         return false;

      if(!SymbolSelect(symbol, true))
         return false;

      return true;
   }

   double GetTickSize(string symbol)
   {
      double tickSize = SymbolInfoDouble(symbol, SYMBOL_TRADE_TICK_SIZE);

      if(tickSize <= 0.0)
         tickSize = SymbolInfoDouble(symbol, SYMBOL_POINT);

      return tickSize;
   }

public:

   // Validate broker trading specifications for the requested symbol.
   bool Validate(string symbol)
   {
      if(!ValidSymbol(symbol))
         return false;

      long tradeMode = 0;

      if(!SymbolInfoInteger(symbol, SYMBOL_TRADE_MODE, tradeMode))
         return false;

      double tickSize = GetTickSize(symbol);
      double point = SymbolInfoDouble(symbol, SYMBOL_POINT);

      double minimum = SymbolInfoDouble(symbol, SYMBOL_VOLUME_MIN);
      double maximum = SymbolInfoDouble(symbol, SYMBOL_VOLUME_MAX);
      double step = SymbolInfoDouble(symbol, SYMBOL_VOLUME_STEP);

      int digits = (int)SymbolInfoInteger(symbol, SYMBOL_DIGITS);

      return tradeMode != SYMBOL_TRADE_MODE_DISABLED &&
             tickSize > 0.0 &&
             point > 0.0 &&
             minimum > 0.0 &&
             maximum >= minimum &&
             step > 0.0 &&
             digits >= 0;
   }

   // Check whether the broker permits the requested direction.
   bool AllowsDirection(string symbol, ENUM_ORDER_TYPE orderType)
   {
      if(!ValidSymbol(symbol))
         return false;

      long mode = 0;

      if(!SymbolInfoInteger(symbol, SYMBOL_TRADE_MODE, mode))
         return false;

      if(mode == SYMBOL_TRADE_MODE_DISABLED ||
         mode == SYMBOL_TRADE_MODE_CLOSEONLY)
         return false;

      if(orderType == ORDER_TYPE_BUY)
      {
         return mode == SYMBOL_TRADE_MODE_FULL ||
                mode == SYMBOL_TRADE_MODE_LONGONLY;
      }

      if(orderType == ORDER_TYPE_SELL)
      {
         return mode == SYMBOL_TRADE_MODE_FULL ||
                mode == SYMBOL_TRADE_MODE_SHORTONLY;
      }

      return false;
   }

   // Compatibility with existing EA calls using one argument.
   bool AllowsDirection(ENUM_ORDER_TYPE orderType)
   {
      return AllowsDirection(_Symbol, orderType);
   }

   // Broker minimum stop distance, including a small point allowance.
   double MinimumStopDistance(string symbol)
   {
      if(!ValidSymbol(symbol))
         return 0.0;

      double point = SymbolInfoDouble(symbol, SYMBOL_POINT);

      if(point <= 0.0)
         return 0.0;

      long stops = 0;
      long freeze = 0;

      if(!SymbolInfoInteger(symbol, SYMBOL_TRADE_STOPS_LEVEL, stops))
         return 0.0;

      if(!SymbolInfoInteger(symbol, SYMBOL_TRADE_FREEZE_LEVEL, freeze))
         return 0.0;

      long required = stops > freeze ? stops : freeze;

      return ((double)required + 2.0) * point;
   }

   // Normalize volume downward without exceeding requested volume.
   double NormalizeVolume(string symbol, double requestedVolume)
   {
      if(!ValidSymbol(symbol) || requestedVolume <= 0.0)
         return 0.0;

      double minimum = SymbolInfoDouble(symbol, SYMBOL_VOLUME_MIN);
      double maximum = SymbolInfoDouble(symbol, SYMBOL_VOLUME_MAX);
      double step = SymbolInfoDouble(symbol, SYMBOL_VOLUME_STEP);

      if(minimum <= 0.0 || maximum < minimum || step <= 0.0)
         return 0.0;

      if(requestedVolume < minimum - 1e-8)
         return 0.0;

      double capped = MathMin(requestedVolume, maximum);

      // Broker volume steps are measured from the minimum volume.
      double steps = MathFloor((capped - minimum) / step + 1e-9);

      if(steps < 0.0)
         return 0.0;

      double volume = minimum + steps * step;

      volume = NormalizeDouble(volume, VolumePrecision(step));

      if(volume < minimum - 1e-8 ||
         volume > maximum + 1e-8 ||
         volume > requestedVolume + 1e-8)
      {
         return 0.0;
      }

      return volume;
   }

   // Normalize a price to the nearest valid tick.
   double NormalizePrice(string symbol, double price)
   {
      if(!ValidSymbol(symbol) || price <= 0.0)
         return 0.0;

      double tickSize = GetTickSize(symbol);
      int digits = (int)SymbolInfoInteger(symbol, SYMBOL_DIGITS);

      if(tickSize <= 0.0 || digits < 0)
         return 0.0;

      double normalized = MathRound(price / tickSize) * tickSize;

      return NormalizeDouble(normalized, digits);
   }

   // Round downward to a valid tick.
   double NormalizePriceDown(string symbol, double price)
   {
      if(!ValidSymbol(symbol) || price <= 0.0)
         return 0.0;

      double tickSize = GetTickSize(symbol);
      int digits = (int)SymbolInfoInteger(symbol, SYMBOL_DIGITS);

      if(tickSize <= 0.0 || digits < 0)
         return 0.0;

      double normalized = MathFloor(price / tickSize + 1e-9) * tickSize;

      return NormalizeDouble(normalized, digits);
   }

   // Round upward to a valid tick.
   double NormalizePriceUp(string symbol, double price)
   {
      if(!ValidSymbol(symbol) || price <= 0.0)
         return 0.0;

      double tickSize = GetTickSize(symbol);
      int digits = (int)SymbolInfoInteger(symbol, SYMBOL_DIGITS);

      if(tickSize <= 0.0 || digits < 0)
         return 0.0;

      double normalized = MathCeil(price / tickSize - 1e-9) * tickSize;

      return NormalizeDouble(normalized, digits);
   }

   double MinimumVolume(string symbol)
   {
      if(!ValidSymbol(symbol))
         return 0.0;

      return SymbolInfoDouble(symbol, SYMBOL_VOLUME_MIN);
   }

   double MaximumVolume(string symbol)
   {
      if(!ValidSymbol(symbol))
         return 0.0;

      return SymbolInfoDouble(symbol, SYMBOL_VOLUME_MAX);
   }

   double VolumeStep(string symbol)
   {
      if(!ValidSymbol(symbol))
         return 0.0;

      return SymbolInfoDouble(symbol, SYMBOL_VOLUME_STEP);
   }
};

#endif
