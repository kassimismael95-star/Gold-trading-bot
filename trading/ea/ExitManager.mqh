
#ifndef GOLD_EXIT_MANAGER
#define GOLD_EXIT_MANAGER

#include <Trade/Trade.mqh>

// ============================================================
// GOLD SCALPER AI - POSITION EXIT MANAGER
// Broker-confirmed position closure only.
// No independent exit-signal generation.
// ============================================================

class CExitManager
{
private:

   bool IsOurPosition(
      ulong ticket,
      string symbol,
      long magic
   )
   {
      if(ticket == 0 || symbol == "")
         return false;

      if(!PositionSelectByTicket(ticket))
         return false;

      return (
         PositionGetString(POSITION_SYMBOL) == symbol &&
         PositionGetInteger(POSITION_MAGIC) == magic
      );
   }

   bool IsClosed(ulong ticket)
   {
      if(ticket == 0)
         return true;

      return !PositionSelectByTicket(ticket);
   }

   bool IsSuccessfulRetcode(uint retcode)
   {
      return (
         retcode == TRADE_RETCODE_DONE ||
         retcode == TRADE_RETCODE_DONE_PARTIAL ||
         retcode == TRADE_RETCODE_PLACED
      );
   }

   int CollectManagedTickets(
      string symbol,
      long magic,
      ulong &tickets[]
   )
   {
      ArrayResize(tickets,0);

      if(symbol == "")
         return 0;

      for(int i = PositionsTotal()-1; i >= 0; i--)
      {
         ulong ticket = PositionGetTicket(i);

         if(ticket == 0)
            continue;

         if(!IsOurPosition(ticket,symbol,magic))
            continue;

         int size = ArraySize(tickets);

         if(ArrayResize(tickets,size+1) != size+1)
         {
            Print(
               "ExitManager: unable to expand ticket collection. ",
               "Symbol=",symbol
            );
            break;
         }

         tickets[size] = ticket;
      }

      return ArraySize(tickets);
   }

   bool NoManagedPositionsRemain(
      string symbol,
      long magic
   )
   {
      if(symbol == "")
         return false;

      for(int i = PositionsTotal()-1; i >= 0; i--)
      {
         ulong ticket = PositionGetTicket(i);

         if(ticket != 0 &&
            IsOurPosition(ticket,symbol,magic))
            return false;
      }

      return true;
   }

public:

   bool ClosePosition(
      CTrade &trade,
      ulong ticket,
      string symbol,
      long magic
   )
   {
      if(ticket == 0 || symbol == "")
         return false;

      if(IsClosed(ticket))
      {
         Print(
            "ExitManager: position already closed. Ticket=",
            ticket
         );
         return true;
      }

      if(!IsOurPosition(ticket,symbol,magic))
         return false;

      // Capture stable identity before sending the request.
      ulong expectedIdentifier =
         (ulong)PositionGetInteger(POSITION_IDENTIFIER);

      if(expectedIdentifier == 0)
         return false;

      // Re-select and verify immediately before the request.
      if(!PositionSelectByTicket(ticket))
         return true;

      if(
         (ulong)PositionGetInteger(POSITION_IDENTIFIER)
            != expectedIdentifier ||
         PositionGetString(POSITION_SYMBOL) != symbol ||
         PositionGetInteger(POSITION_MAGIC) != magic
      )
      {
         Print(
            "ExitManager: position identity changed. Ticket=",
            ticket
         );
         return false;
      }

      bool requestAccepted = trade.PositionClose(ticket);

      uint retcode = trade.ResultRetcode();

      // Broker state, not the request return value,
      // determines whether the position has closed.
      if(!PositionSelectByTicket(ticket))
      {
         Print(
            "ExitManager: closure confirmed. Ticket=",
            ticket,
            " Identifier=",
            expectedIdentifier,
            " Retcode=",
            retcode
         );
         return true;
      }

      // Confirm that the remaining ticket is still the
      // same position. Never act on a different position.
      ulong remainingIdentifier =
         (ulong)PositionGetInteger(POSITION_IDENTIFIER);

      if(
         remainingIdentifier != expectedIdentifier ||
         PositionGetString(POSITION_SYMBOL) != symbol ||
         PositionGetInteger(POSITION_MAGIC) != magic
      )
      {
         Print(
            "ExitManager: original position no longer matches. ",
            "Ticket=",
            ticket
         );
         return true;
      }

      Print(
         "ExitManager: position remains open. ",
         "Ticket=",
         ticket,
         " RequestAccepted=",
         requestAccepted,
         " Retcode=",
         retcode,
         " SuccessfulRetcode=",
         IsSuccessfulRetcode(retcode),
         " Description=",
         trade.ResultRetcodeDescription()
      );

      return false;
   }

   bool CloseAll(
      CTrade &trade,
      string symbol,
      long magic
   )
   {
      if(symbol == "")
         return false;

      ulong tickets[];

      int count = CollectManagedTickets(
         symbol,
         magic,
         tickets
      );

      bool allClosed = true;

      for(int i = 0; i < count; i++)
      {
         if(tickets[i] == 0)
         {
            allClosed = false;
            continue;
         }

         if(!ClosePosition(
            trade,
            tickets[i],
            symbol,
            magic
         ))
         {
            allClosed = false;
         }
      }

      bool reconciled =
         NoManagedPositionsRemain(symbol,magic);

      if(!reconciled)
      {
         allClosed = false;

         Print(
            "ExitManager: CloseAll incomplete. ",
            "Matching positions remain open. ",
            "Symbol=",
            symbol,
            " Magic=",
            magic
         );
      }

      return allClosed && reconciled;
   }

   bool PositionIsManaged(
      ulong ticket,
      string symbol,
      long magic
   )
   {
      return IsOurPosition(ticket,symbol,magic);
   }

   bool CloseIfManaged(
      CTrade &trade,
      ulong ticket,
      string symbol,
      long magic
   )
   {
      if(ticket == 0)
         return false;

      if(IsClosed(ticket))
         return true;

      if(!IsOurPosition(ticket,symbol,magic))
         return false;

      return ClosePosition(
         trade,
         ticket,
         symbol,
         magic
      );
   }
};

#endif
