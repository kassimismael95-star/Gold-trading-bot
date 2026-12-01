#ifndef GOLD_ENTRY_MANAGER
#define GOLD_ENTRY_MANAGER

class CEntryManager
{
private:

   // Absolute system limit.
   static const int HARD_MAX_POSITIONS = 18;

public:

   CEntryManager()
   {
   }

   // =====================================================
   // ORIGINAL ENTRY AUTHORIZATION
   // =====================================================

   bool CanEnter(
      int currentPositions,
      int maximumPositions,
      bool enabled,
      bool emergency,
      bool riskLocked
   )
   {
      // Respect existing manual controls.
      if(!enabled)
         return false;

      if(emergency)
         return false;

      if(riskLocked)
         return false;

      // Reject invalid position counts.
      if(currentPositions < 0)
         return false;

      // Reject invalid configured limits.
      if(maximumPositions <= 0)
         return false;

      // Enforce the absolute 18-position ceiling.
      int effectiveMaximum = maximumPositions;

      if(effectiveMaximum > HARD_MAX_POSITIONS)
         effectiveMaximum = HARD_MAX_POSITIONS;

      // Do not authorize entries beyond available capacity.
      if(currentPositions >= effectiveMaximum)
         return false;

      // No additional signal, timeframe, spread,
      // market-phase, or intelligence-based entry filters.
      return true;
   }
};

#endif
