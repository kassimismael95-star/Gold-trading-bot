
#ifndef GOLD_POSITION_TRACKER
#define GOLD_POSITION_TRACKER

// ============================================================
// GOLD SCALPER AI - BROKER POSITION TRACKER
// Broker state is authoritative.
// This module never opens, modifies or closes trades.
// ============================================================

struct SManagedPositionSnapshot
{
   ulong ticket;
   ulong identifier;

   string symbol;
   string comment;

   long magic;
   long openTime;

   ENUM_POSITION_TYPE direction;

   double openPrice;
   double currentPrice;

   double stopLoss;
   double takeProfit;

   double currentVolume;
   double floatingProfit;
   double swap;

   bool valid;
};

class CPositionTracker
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

   bool ValidPositive(double value)
   {
      return ValidNumber(value) && value > 0.0;
   }

   bool ValidNonNegative(double value)
   {
      return ValidNumber(value) && value >= 0.0;
   }

   bool ValidDirection(ENUM_POSITION_TYPE direction)
   {
      return (
         direction == POSITION_TYPE_BUY ||
         direction == POSITION_TYPE_SELL
      );
   }

   bool Matches(
      ulong ticket,
      string symbol,
      long magic
   )
   {
      if(ticket == 0 || symbol == "")
         return false;

      if(!PositionSelectByTicket(ticket))
         return false;

      if(PositionGetString(POSITION_SYMBOL) != symbol)
         return false;

      if(PositionGetInteger(POSITION_MAGIC) != magic)
         return false;

      return true;
   }

   void ResetSnapshot(
      SManagedPositionSnapshot &snapshot
   )
   {
      snapshot.ticket = 0;
      snapshot.identifier = 0;

      snapshot.symbol = "";
      snapshot.comment = "";

      snapshot.magic = 0;
      snapshot.openTime = 0;

      snapshot.direction = (ENUM_POSITION_TYPE)-1;

      snapshot.openPrice = 0.0;
      snapshot.currentPrice = 0.0;

      snapshot.stopLoss = 0.0;
      snapshot.takeProfit = 0.0;

      snapshot.currentVolume = 0.0;
      snapshot.floatingProfit = 0.0;
      snapshot.swap = 0.0;

      snapshot.valid = false;
   }

public:

   int Count(string symbol, long magic)
   {
      if(symbol == "")
         return 0;

      int count = 0;

      for(int i = PositionsTotal() - 1; i >= 0; i--)
      {
         ulong ticket = PositionGetTicket(i);

         if(ticket != 0 && Matches(ticket,symbol,magic))
            count++;
      }

      return count;
   }

   ulong TicketAt(
      string symbol,
      long magic,
      int requestedIndex
   )
   {
      if(symbol == "" || requestedIndex < 0)
         return 0;

      int currentIndex = 0;

      for(int i = PositionsTotal() - 1; i >= 0; i--)
      {
         ulong ticket = PositionGetTicket(i);

         if(ticket == 0 || !Matches(ticket,symbol,magic))
            continue;

         if(currentIndex == requestedIndex)
            return ticket;

         currentIndex++;
      }

      return 0;
   }

   bool IsManagedPosition(
      ulong ticket,
      string symbol,
      long magic
   )
   {
      return Matches(ticket,symbol,magic);
   }

   ulong Identifier(ulong ticket)
   {
      if(ticket == 0 || !PositionSelectByTicket(ticket))
         return 0;

      return (ulong)PositionGetInteger(POSITION_IDENTIFIER);
   }

   ulong FindTicketByIdentifier(
      ulong identifier,
      string symbol,
      long magic
   )
   {
      if(identifier == 0 || symbol == "")
         return 0;

      for(int i = PositionsTotal() - 1; i >= 0; i--)
      {
         ulong ticket = PositionGetTicket(i);

         if(ticket == 0 || !Matches(ticket,symbol,magic))
            continue;

         ulong currentIdentifier =
            (ulong)PositionGetInteger(POSITION_IDENTIFIER);

         if(currentIdentifier == identifier)
            return ticket;
      }

      return 0;
   }

   double Volume(
      ulong ticket,
      string symbol,
      long magic
   )
   {
      if(!Matches(ticket,symbol,magic))
         return 0.0;

      double volume = PositionGetDouble(POSITION_VOLUME);

      return ValidPositive(volume) ? volume : 0.0;
   }

   double FloatingProfit(
      ulong ticket,
      string symbol,
      long magic
   )
   {
      if(!Matches(ticket,symbol,magic))
         return 0.0;

      double profit = PositionGetDouble(POSITION_PROFIT);
      double swap = PositionGetDouble(POSITION_SWAP);

      if(!ValidNumber(profit) || !ValidNumber(swap))
         return 0.0;

      double result = profit + swap;

      return ValidNumber(result) ? result : 0.0;
   }

   ENUM_POSITION_TYPE Direction(
      ulong ticket,
      string symbol,
      long magic
   )
   {
      if(!Matches(ticket,symbol,magic))
         return (ENUM_POSITION_TYPE)-1;

      ENUM_POSITION_TYPE direction =
         (ENUM_POSITION_TYPE)PositionGetInteger(POSITION_TYPE);

      return ValidDirection(direction)
         ? direction
         : (ENUM_POSITION_TYPE)-1;
   }

   double OpenPrice(
      ulong ticket,
      string symbol,
      long magic
   )
   {
      if(!Matches(ticket,symbol,magic))
         return 0.0;

      double value = PositionGetDouble(POSITION_PRICE_OPEN);

      return ValidPositive(value) ? value : 0.0;
   }

   double StopLoss(
      ulong ticket,
      string symbol,
      long magic
   )
   {
      if(!Matches(ticket,symbol,magic))
         return 0.0;

      double value = PositionGetDouble(POSITION_SL);

      return ValidNonNegative(value) ? value : 0.0;
   }

   double TakeProfit(
      ulong ticket,
      string symbol,
      long magic
   )
   {
      if(!Matches(ticket,symbol,magic))
         return 0.0;

      double value = PositionGetDouble(POSITION_TP);

      return ValidNonNegative(value) ? value : 0.0;
   }

   bool ReadSnapshot(
      ulong ticket,
      string symbol,
      long magic,
      SManagedPositionSnapshot &snapshot
   )
   {
      ResetSnapshot(snapshot);

      if(!Matches(ticket,symbol,magic))
         return false;

      snapshot.ticket = ticket;

      snapshot.identifier =
         (ulong)PositionGetInteger(POSITION_IDENTIFIER);

      snapshot.symbol =
         PositionGetString(POSITION_SYMBOL);

      snapshot.comment =
         PositionGetString(POSITION_COMMENT);

      snapshot.magic =
         PositionGetInteger(POSITION_MAGIC);

      snapshot.openTime =
         PositionGetInteger(POSITION_TIME);

      snapshot.direction =
         (ENUM_POSITION_TYPE)PositionGetInteger(POSITION_TYPE);

      snapshot.openPrice =
         PositionGetDouble(POSITION_PRICE_OPEN);

      snapshot.stopLoss =
         PositionGetDouble(POSITION_SL);

      snapshot.takeProfit =
         PositionGetDouble(POSITION_TP);

      snapshot.currentVolume =
         PositionGetDouble(POSITION_VOLUME);

      snapshot.swap =
         PositionGetDouble(POSITION_SWAP);

      double profit =
         PositionGetDouble(POSITION_PROFIT);

      if(!ValidNumber(profit) || !ValidNumber(snapshot.swap))
      {
         ResetSnapshot(snapshot);
         return false;
      }

      snapshot.floatingProfit = profit + snapshot.swap;

      if(!ValidNumber(snapshot.floatingProfit))
      {
         ResetSnapshot(snapshot);
         return false;
      }

      MqlTick tick;

      if(!SymbolInfoTick(symbol,tick))
      {
         ResetSnapshot(snapshot);
         return false;
      }

      if(
         !ValidPositive(tick.bid) ||
         !ValidPositive(tick.ask) ||
         tick.ask < tick.bid
      )
      {
         ResetSnapshot(snapshot);
         return false;
      }

      if(snapshot.direction == POSITION_TYPE_BUY)
         snapshot.currentPrice = tick.bid;
      else if(snapshot.direction == POSITION_TYPE_SELL)
         snapshot.currentPrice = tick.ask;
      else
      {
         ResetSnapshot(snapshot);
         return false;
      }

      if(
         snapshot.identifier == 0 ||
         snapshot.symbol != symbol ||
         snapshot.magic != magic ||
         snapshot.openTime <= 0 ||
         !ValidDirection(snapshot.direction) ||
         !ValidPositive(snapshot.openPrice) ||
         !ValidPositive(snapshot.currentVolume) ||
         !ValidPositive(snapshot.currentPrice) ||
         !ValidNonNegative(snapshot.stopLoss) ||
         !ValidNonNegative(snapshot.takeProfit)
      )
      {
         ResetSnapshot(snapshot);
         return false;
      }

      // Reconfirm the ticket and identity after reading data.
      // This prevents returning a snapshot for a position that
      // disappeared or changed during the read.
      if(!Matches(ticket,symbol,magic))
      {
         ResetSnapshot(snapshot);
         return false;
      }

      ulong confirmedIdentifier =
         (ulong)PositionGetInteger(POSITION_IDENTIFIER);

      if(confirmedIdentifier != snapshot.identifier)
      {
         ResetSnapshot(snapshot);
         return false;
      }

      snapshot.valid = true;

      return true;
   }
};

#endif
