
#ifndef GOLD_EXIT_MANAGER
#define GOLD_EXIT_MANAGER

#include <Trade/Trade.mqh>

// ============================================================
// GOLD SCALPER AI - POSITION EXIT MANAGER
// ============================================================
// Responsibilities:
// - Close a specific managed broker position.
// - Close all matching positions when explicitly requested.
// - Verify ownership before every close request.
// - Reconcile closure against broker-side position state.
//
// This class does not independently generate exit signals.
// CPositionManager and the intelligence supervisor decide
// when an individual position should be closed.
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
      if(
         ticket == 0 ||
         symbol == ""
      )
      {
         return false;
      }

      if(!PositionSelectByTicket(ticket))
         return false;

      if(PositionGetString(POSITION_SYMBOL) != symbol)
         return false;

      if(PositionGetInteger(POSITION_MAGIC) != magic)
         return false;

      return true;
   }

   // Broker-side confirmation that the ticket is no longer open.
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

   // Collect matching tickets before closing.
   // This prevents position-index changes from causing skips.
   int CollectManagedTickets(
      string symbol,
      long magic,
      ulong &tickets[]
   )
   {
      ArrayResize(tickets, 0);

      if(symbol == "")
         return 0;

      int total = PositionsTotal();

      for(int i = total - 1; i >= 0; i--)
      {
         ulong ticket = PositionGetTicket(i);

         if(ticket == 0)
            continue;

         if(!IsOurPosition(ticket, symbol, magic))
            continue;

         int size = ArraySize(tickets);

         if(ArrayResize(tickets, size + 1) != size + 1)
         {
            Print(
               "Unable to expand exit ticket collection. ",
               "Symbol=",
               symbol
            );

            break;
         }

         tickets[size] = ticket;
      }

      return ArraySize(tickets);
   }

   // Final reconciliation against current broker positions.
   bool NoManagedPositionsRemain(
      string symbol,
      long magic
   )
   {
      if(symbol == "")
         return false;

      for(int i = PositionsTotal() - 1; i >= 0; i--)
      {
         ulong ticket = PositionGetTicket(i);

         if(ticket == 0)
            continue;

         if(IsOurPosition(ticket, symbol, magic))
            return false;
      }

      return true;
   }

public:

   // Close one specific broker position.
   bool ClosePosition(
      CTrade &trade,
      ulong ticket,
      string symbol,
      long magic
   )
   {
      if(ticket == 0 || symbol == "")
         return false;

      // If the position disappeared before this request,
      // closure is already confirmed.
      if(IsClosed(ticket))
      {
         Print(
            "Position already closed. Ticket=",
            ticket
         );

         return true;
      }

      // Never close a position belonging to another symbol
      // or magic number.
      if(!IsOurPosition(ticket, symbol, magic))
         return false;

      bool requestAccepted =
         trade.PositionClose(ticket);

      uint retcode =
         trade.ResultRetcode();

      // Broker-side state is authoritative.
      if(IsClosed(ticket))
      {
         Print(
            "Position closure confirmed. Ticket=",
            ticket,
            " Retcode=",
            retcode
         );

         return true;
      }

      Print(
         "Position remains open after close request. ",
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

   // Close every position belonging to this EA and symbol.
   bool CloseAll(
      CTrade &trade,
      string symbol,
      long magic
   )
   {
      if(symbol == "")
         return false;

      ulong tickets[];

      int count =
         CollectManagedTickets(
            symbol,
            magic,
            tickets
         );

      bool allClosed = true;

      // Work from the collected ticket list rather than
      // repeatedly relying on changing position indexes.
      for(int i = 0; i < count; i++)
      {
         ulong ticket = tickets[i];

         if(ticket == 0)
         {
            allClosed = false;
            continue;
         }

         if(!ClosePosition(
            trade,
            ticket,
            symbol,
            magic
         ))
         {
            allClosed = false;
         }
      }

      // Final broker-side reconciliation.
      // A successful request is not treated as proof of closure.
      bool reconciled =
         NoManagedPositionsRemain(symbol, magic);

      if(!reconciled)
      {
         allClosed = false;

         Print(
            "CloseAll incomplete. Some matching positions remain open. ",
            "Symbol=",
            symbol,
            " Magic=",
            magic
         );
      }

      return allClosed && reconciled;
   }

   // Check whether a specific position still belongs to this EA.
   bool PositionIsManaged(
      ulong ticket,
      string symbol,
      long magic
   )
   {
      return IsOurPosition(ticket, symbol, magic);
   }

   // Close a position only when its identity still matches.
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

      if(!IsOurPosition(ticket, symbol, magic))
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
