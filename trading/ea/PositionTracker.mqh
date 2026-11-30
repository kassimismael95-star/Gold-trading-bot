
#ifndef GOLD_POSITION_TRACKER
#define GOLD_POSITION_TRACKER

// ============================================================
// GOLD SCALPER AI - BROKER POSITION TRACKER
// ============================================================
// MT5 broker state is authoritative.
// This class never opens, modifies or closes trades.
//
// Responsibilities:
// - Identify EA-owned broker positions.
// - Track positions independently by stable identifier.
// - Capture validated broker-confirmed snapshots.
// - Provide reliable data to post-entry intelligence.
// - Never manufacture missing broker values.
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

   // Includes floating profit and swap.
   double floatingProfit;

   // Kept separately for reporting and reconciliation.
   double swap;

   bool valid;
};

class CPositionTracker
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

   bool ValidNonNegative(double value)
   {
      return (
         ValidNumber(value) &&
         value >= 0.0
      );
   }

   bool ValidDirection(ENUM_POSITION_TYPE direction)
   {
      return (
         direction == POSITION_TYPE_BUY ||
         direction == POSITION_TYPE_SELL
      );
   }

   // Always reselect the ticket before reading broker properties.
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

   // Count broker-confirmed positions.
   int Count(string symbol, long magic)
   {
      if(symbol == "")
         return 0;

      int count = 0;

      for(int i = PositionsTotal() - 1; i >= 0; i--)
      {
         ulong ticket = PositionGetTicket(i);

         if(ticket == 0)
            continue;

         if(Matches(ticket, symbol, magic))
            count++;
      }

      return count;
   }

   // Retrieve a managed ticket by index.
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

         if(ticket == 0)
            continue;

         if(!Matches(ticket, symbol, magic))
            continue;

         if(currentIndex == requestedIndex)
            return ticket;

         currentIndex++;
      }

      return 0;
   }

   // Verify EA ownership.
   bool IsManagedPosition(
      ulong ticket,
      string symbol,
      long magic
   )
   {
      return Matches(ticket, symbol, magic);
   }

   // Read stable broker position identifier.
   ulong Identifier(ulong ticket)
   {
      if(ticket == 0 || !PositionSelectByTicket(ticket))
         return 0;

      ulong identifier =
         (ulong)PositionGetInteger(POSITION_IDENTIFIER);

      return identifier;
   }

   // Find a position using its stable identifier.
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

         if(ticket == 0)
            continue;

         if(!Matches(ticket, symbol, magic))
            continue;

         ulong currentIdentifier =
            (ulong)PositionGetInteger(POSITION_IDENTIFIER);

         if(currentIdentifier == identifier)
            return ticket;
      }

      return 0;
   }

   // Read current position volume.
   double Volume(
      ulong ticket,
      string symbol,
      long magic
   )
   {
      if(!Matches(ticket, symbol, magic))
         return 0.0;

      double volume =
         PositionGetDouble(POSITION_VOLUME);

      if(!ValidPositive(volume))
         return 0.0;

      return volume;
   }

   // Floating profit including swap.
   double FloatingProfit(
      ulong ticket,
      string symbol,
      long magic
   )
   {
      if(!Matches(ticket, symbol, magic))
         return 0.0;

      double profit =
         PositionGetDouble(POSITION_PROFIT);

      double swap =
         PositionGetDouble(POSITION_SWAP);

      if(!ValidNumber(profit) || !ValidNumber(swap))
         return 0.0;

      return profit + swap;
   }

   // Read direction.
   ENUM_POSITION_TYPE Direction(
      ulong ticket,
      string symbol,
      long magic
   )
   {
      if(!Matches(ticket, symbol, magic))
         return (ENUM_POSITION_TYPE)-1;

      ENUM_POSITION_TYPE direction =
         (ENUM_POSITION_TYPE)
         PositionGetInteger(POSITION_TYPE);

      if(!ValidDirection(direction))
         return (ENUM_POSITION_TYPE)-1;

      return direction;
   }

   // Read entry price.
   double OpenPrice(
      ulong ticket,
      string symbol,
      long magic
   )
   {
      if(!Matches(ticket, symbol, magic))
         return 0.0;

      double price =
         PositionGetDouble(POSITION_PRICE_OPEN);

      if(!ValidPositive(price))
         return 0.0;

      return price;
   }

   // Read stop-loss.
   double StopLoss(
      ulong ticket,
      string symbol,
      long magic
   )
   {
      if(!Matches(ticket, symbol, magic))
         return 0.0;

      double value =
         PositionGetDouble(POSITION_SL);

      if(!ValidNonNegative(value))
         return 0.0;

      return value;
   }

   // Read take-profit.
   double TakeProfit(
      ulong ticket,
      string symbol,
      long magic
   )
   {
      if(!Matches(ticket, symbol, magic))
         return 0.0;

      double value =
         PositionGetDouble(POSITION_TP);

      if(!ValidNonNegative(value))
         return 0.0;

      return value;
   }

   // Capture a complete broker-confirmed snapshot.
   bool ReadSnapshot(
      ulong ticket,
      string symbol,
      long magic,
      SManagedPositionSnapshot &snapshot
   )
   {
      ResetSnapshot(snapshot);

      if(!Matches(ticket, symbol, magic))
         return false;

      snapshot.ticket = ticket;

      snapshot.identifier =
         (ulong)PositionGetInteger(
            POSITION_IDENTIFIER
         );

      snapshot.symbol =
         PositionGetString(POSITION_SYMBOL);

      snapshot.comment =
         PositionGetString(POSITION_COMMENT);

      snapshot.magic =
         PositionGetInteger(POSITION_MAGIC);

      snapshot.openTime =
         PositionGetInteger(POSITION_TIME);

      snapshot.direction =
         (ENUM_POSITION_TYPE)
         PositionGetInteger(POSITION_TYPE);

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

      if(!ValidNumber(profit) ||
         !ValidNumber(snapshot.swap))
      {
         ResetSnapshot(snapshot);
         return false;
      }

      snapshot.floatingProfit =
         profit + snapshot.swap;

      // A missing or invalid tick means no valid snapshot.
      MqlTick tick;

      if(!SymbolInfoTick(symbol, tick))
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

      // Validate broker-confirmed position data.
      // SL or TP may legitimately be zero; do not invent them.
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
         !ValidNonNegative(snapshot.takeProfit) ||
         !ValidNumber(snapshot.floatingProfit)
      )
      {
         ResetSnapshot(snapshot);
         return false;
      }

      snapshot.valid = true;

      return true;
   }
};

#endif
