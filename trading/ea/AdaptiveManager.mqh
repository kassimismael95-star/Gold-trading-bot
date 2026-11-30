
#ifndef GOLD_ADAPTIVE_MANAGER
#define GOLD_ADAPTIVE_MANAGER

// ============================================================
// GOLD SCALPER AI - ADAPTIVE PERFORMANCE TRACKER
// ============================================================
// Records historical trading outcomes for performance
// monitoring and future controlled research.
//
// IMPORTANT:
// - Does not change the original entry strategy.
// - Does not change confidence calculations.
// - Does not change original lot sizing.
// - Does not block, delay or filter entries.
// - Does not independently manage open positions.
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
      return MathIsValidNumber(value);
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
      {
         return 0;
      }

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

   void Persist()
   {
      if(accountId <= 0)
         return;

      GlobalVariableSet(
         Key("wins"),
         (double)winStreak
      );

      GlobalVariableSet(
         Key("losses"),
         (double)lossStreak
      );

      GlobalVariableSet(
         Key("total_wins"),
         (double)totalWins
      );

      GlobalVariableSet(
         Key("total_losses"),
         (double)totalLosses
      );

      GlobalVariableSet(
         Key("winning_profit"),
         totalWinningProfit
      );

      GlobalVariableSet(
         Key("losing_profit"),
         totalLosingProfit
      );

      // Request persistence of terminal global variables.
      GlobalVariablesFlush();
   }

public:

   CAdaptiveManager()
   {
      accountId = 0;
      ResetStatistics();
   }

   // Initialize and recover account-specific statistics.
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

      totalWinningProfit =
         ReadProfit("winning_profit");

      totalLosingProfit =
         ReadProfit("losing_profit");
   }

   // Records each closing deal once.
   //
   // Learning remains observational and never changes
   // original entries, confidence or lot sizing.
   void RecordOutcome(
      long id,
      ulong dealId,
      double pnl
   )
   {
      if(id != accountId || accountId <= 0)
         return;

      if(dealId == 0 || !ValidNumber(pnl))
         return;

      string marker =
         "GoldAdaptiveDeal_" +
         (string)id + "_" +
         (string)dealId;

      // Prevent processing the same deal twice.
      if(GlobalVariableCheck(marker))
         return;

      // Claim this deal before updating statistics.
      // This provides at-most-once processing across restarts.
      GlobalVariableSet(marker, 1.0);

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

      Persist();
   }

   // Learning must never change the original lot size.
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
      return totalWinningProfit -
             totalLosingProfit;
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
