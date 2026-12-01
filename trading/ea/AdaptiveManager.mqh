
#ifndef GOLD_ADAPTIVE_MANAGER
#define GOLD_ADAPTIVE_MANAGER

// ============================================================
// GOLD SCALPER AI - ADAPTIVE PERFORMANCE TRACKER
// Observational statistics only.
// Never changes entries, confidence, lot sizing or exits.
// ============================================================

class CAdaptiveManager
{
private:

   long accountId;

   int winStreak;
   int lossStreak;
   int totalWins;
   int totalLosses;

   double totalWinningProfit;
   double totalLosingProfit;

   string Key(string suffix)
   {
      return "GoldAdaptive_" +
             (string)accountId + "_" + suffix;
   }

   string DealMarker(ulong dealId)
   {
      return "GoldAdaptiveDeal_" +
             (string)accountId + "_" +
             (string)dealId;
   }

   void ResetStatistics()
   {
      winStreak = 0;
      lossStreak = 0;
      totalWins = 0;
      totalLosses = 0;

      totalWinningProfit = 0.0;
      totalLosingProfit = 0.0;
   }

   bool ValidNumber(double value)
   {
      return (
         MathIsValidNumber(value) &&
         value < DBL_MAX &&
         value > -DBL_MAX
      );
   }

   int ReadCounter(string suffix)
   {
      string key = Key(suffix);

      if(!GlobalVariableCheck(key))
         return 0;

      double value = GlobalVariableGet(key);

      if(
         !ValidNumber(value) ||
         value < 0.0 ||
         value > 2147483647.0
      )
         return 0;

      return (int)value;
   }

   double ReadProfit(string suffix)
   {
      string key = Key(suffix);

      if(!GlobalVariableCheck(key))
         return 0.0;

      double value = GlobalVariableGet(key);

      if(!ValidNumber(value) || value < 0.0)
         return 0.0;

      return value;
   }

   bool Persist()
   {
      if(accountId <= 0)
         return false;

      bool success = true;

      if(GlobalVariableSet(Key("wins"),(double)winStreak) == 0)
         success = false;

      if(GlobalVariableSet(Key("losses"),(double)lossStreak) == 0)
         success = false;

      if(GlobalVariableSet(Key("total_wins"),(double)totalWins) == 0)
         success = false;

      if(GlobalVariableSet(Key("total_losses"),(double)totalLosses) == 0)
         success = false;

      if(GlobalVariableSet(Key("winning_profit"),totalWinningProfit) == 0)
         success = false;

      if(GlobalVariableSet(Key("losing_profit"),totalLosingProfit) == 0)
         success = false;

      GlobalVariablesFlush();

      return success;
   }

public:

   CAdaptiveManager()
   {
      accountId = 0;
      ResetStatistics();
   }

   void Init(long id)
   {
      accountId = id;

      ResetStatistics();

      if(accountId <= 0)
         return;

      winStreak = ReadCounter("wins");
      lossStreak = ReadCounter("losses");

      totalWins = ReadCounter("total_wins");
      totalLosses = ReadCounter("total_losses");

      totalWinningProfit = ReadProfit("winning_profit");
      totalLosingProfit = ReadProfit("losing_profit");
   }

   // Records each closing deal once.
   // Statistics are observational only.
   void RecordOutcome(
      long id,
      ulong dealId,
      double pnl
   )
   {
      if(
         id != accountId ||
         accountId <= 0 ||
         dealId == 0 ||
         !ValidNumber(pnl)
      )
         return;

      string marker = DealMarker(dealId);

      if(GlobalVariableCheck(marker))
         return;

      // Preserve the previous state in case persistence fails.
      int oldWinStreak = winStreak;
      int oldLossStreak = lossStreak;
      int oldTotalWins = totalWins;
      int oldTotalLosses = totalLosses;

      double oldWinningProfit = totalWinningProfit;
      double oldLosingProfit = totalLosingProfit;

      if(pnl > 0.0)
      {
         if(winStreak < 2147483647)
            winStreak++;

         lossStreak = 0;

         if(totalWins < 2147483647)
            totalWins++;

         totalWinningProfit += pnl;
      }
      else if(pnl < 0.0)
      {
         if(lossStreak < 2147483647)
            lossStreak++;

         winStreak = 0;

         if(totalLosses < 2147483647)
            totalLosses++;

         totalLosingProfit += MathAbs(pnl);
      }
      else
      {
         // A zero-PnL deal is not a win or loss.
         return;
      }

      if(
         !ValidNumber(totalWinningProfit) ||
         !ValidNumber(totalLosingProfit)
      )
      {
         winStreak = oldWinStreak;
         lossStreak = oldLossStreak;
         totalWins = oldTotalWins;
         totalLosses = oldTotalLosses;
         totalWinningProfit = oldWinningProfit;
         totalLosingProfit = oldLosingProfit;
         return;
      }

      // Save statistics first.
      if(!Persist())
      {
         winStreak = oldWinStreak;
         lossStreak = oldLossStreak;
         totalWins = oldTotalWins;
         totalLosses = oldTotalLosses;
         totalWinningProfit = oldWinningProfit;
         totalLosingProfit = oldLosingProfit;
         return;
      }

      // Publish the deal marker only after statistics persist.
      if(GlobalVariableSet(marker,1.0) == 0)
      {
         // If marker publication fails, a future replay may
         // count this deal again. Do not silently hide that risk.
         Print(
            "GoldAdaptive: failed to save deal marker ",
            (string)dealId
         );
         return;
      }

      GlobalVariablesFlush();
   }

   // Learning never changes original lot size.
   double VolumeMultiplier()
   {
      return 1.0;
   }

   // No additional entry-confidence filter.
   int MinimumConfidence()
   {
      return 0;
   }

   int WinStreak()
   {
      return winStreak;
   }

   int LossStreak()
   {
      return lossStreak;
   }

   int TotalWins()
   {
      return totalWins;
   }

   int TotalLosses()
   {
      return totalLosses;
   }

   double TotalWinningProfit()
   {
      return totalWinningProfit;
   }

   double TotalLosingProfit()
   {
      return totalLosingProfit;
   }

   double NetRecordedProfit()
   {
      return totalWinningProfit - totalLosingProfit;
   }

   double WinRate()
   {
      int total = totalWins + totalLosses;

      if(total <= 0)
         return 0.0;

      return (
         (double)totalWins /
         (double)total
      ) * 100.0;
   }
};

#endif
