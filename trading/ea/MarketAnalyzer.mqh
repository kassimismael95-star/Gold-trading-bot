
#ifndef GOLD_MARKET_ANALYZER
#define GOLD_MARKET_ANALYZER

// Post-entry market intelligence only.
// This module does not generate, filter, delay, or modify entry signals.

enum ENUM_GOLD_MARKET_PHASE
{
   GOLD_PHASE_UNKNOWN = 0,
   GOLD_PHASE_COMPRESSION = 1,
   GOLD_PHASE_EMERGENCE = 2,
   GOLD_PHASE_TRENDING = 3,
   GOLD_PHASE_ACCELERATION = 4,
   GOLD_PHASE_MATURITY = 5,
   GOLD_PHASE_EXHAUSTION = 6,
   GOLD_PHASE_UNSTABLE = 7
};

struct SMarketState
{
   // Existing fields retained for compatibility.
   double atr;
   double averageRange;
   double volatilityRatio;
   double momentum;
   double previousMomentum;
   int trend;
   bool momentumStrengthening;
   bool momentumWeakening;
   bool dataValid;

   // Expanded market intelligence.
   double marketScore;
   int marketGrade;
   double movementWeight;
   double structureScore;
   double volatilityScore;
   double spreadScore;
   double dataQualityScore;
   double bullishPressure;
   double bearishPressure;
   double reversalRisk;
   double breakoutStrength;
   int breakoutDirection;
   double spreadPoints;
   double spreadAtrRatio;
   double candleBodyRatio;
   double wickRejectionRatio;
   double normalizedMomentum;
   int trendM5;
   int trendM15;
   int alignedTimeframes;
   ENUM_GOLD_MARKET_PHASE phase;
};

class CMarketAnalyzer
{
private:

   double Clamp(double value, double minimum, double maximum)
   {
      return MathMax(minimum, MathMin(maximum, value));
   }

   bool ValidPrice(double value)
   {
      return MathIsValidNumber(value) &&
             value > 0.0 &&
             value < DBL_MAX;
   }

   double AverageRange(MqlRates &rates[], int start, int count)
   {
      int available = ArraySize(rates);

      if(count <= 0 || start < 0 || start + count > available)
         return 0.0;

      double total = 0.0;

      for(int i = start; i < start + count; i++)
      {
         double range = rates[i].high - rates[i].low;

         if(range < 0.0 || !MathIsValidNumber(range))
            return 0.0;

         total += range;
      }

      return total / (double)count;
   }

   void ResetState(SMarketState &state)
   {
      state.atr = 0.0;
      state.averageRange = 0.0;
      state.volatilityRatio = 1.0;
      state.momentum = 0.0;
      state.previousMomentum = 0.0;
      state.trend = 0;

      state.momentumStrengthening = false;
      state.momentumWeakening = false;
      state.dataValid = false;

      state.marketScore = 0.0;
      state.marketGrade = 0;
      state.movementWeight = 0.0;
      state.structureScore = 0.0;
      state.volatilityScore = 0.0;
      state.spreadScore = 0.0;
      state.dataQualityScore = 0.0;

      state.bullishPressure = 0.0;
      state.bearishPressure = 0.0;
      state.reversalRisk = 0.0;
      state.breakoutStrength = 0.0;
      state.breakoutDirection = 0;

      state.spreadPoints = 0.0;
      state.spreadAtrRatio = 0.0;
      state.candleBodyRatio = 0.0;
      state.wickRejectionRatio = 0.0;
      state.normalizedMomentum = 0.0;

      state.trendM5 = 0;
      state.trendM15 = 0;
      state.alignedTimeframes = 0;

      state.phase = GOLD_PHASE_UNKNOWN;
   }

   double ATRFromRates(MqlRates &rates[], int period)
   {
      if(period < 2 || ArraySize(rates) < period + 1)
         return 0.0;

      double total = 0.0;

      for(int i = 0; i < period; i++)
      {
         if(!ValidPrice(rates[i].high) ||
            !ValidPrice(rates[i].low) ||
            !ValidPrice(rates[i + 1].close))
         {
            return 0.0;
         }

         double tr = MathMax(
            rates[i].high - rates[i].low,
            MathMax(
               MathAbs(rates[i].high - rates[i + 1].close),
               MathAbs(rates[i].low - rates[i + 1].close)
            )
         );

         if(tr < 0.0 || !MathIsValidNumber(tr))
            return 0.0;

         total += tr;
      }

      return total / (double)period;
   }

   double StructurePressure(MqlRates &rates[], bool bullish)
   {
      if(ArraySize(rates) < 6)
         return 0.0;

      int directional = 0;
      int higherOrLowerCloses = 0;

      for(int i = 0; i < 5; i++)
      {
         bool candleDirection = bullish
            ? rates[i].close > rates[i].open
            : rates[i].close < rates[i].open;

         if(candleDirection)
            directional++;

         bool closeProgress = bullish
            ? rates[i].close > rates[i + 1].close
            : rates[i].close < rates[i + 1].close;

         if(closeProgress)
            higherOrLowerCloses++;
      }

      return Clamp(
         (double)directional * 10.0 +
         (double)higherOrLowerCloses * 10.0,
         0.0,
         100.0
      );
   }

   double CalculateBreakoutStrength(
      MqlRates &rates[],
      double atr,
      int &direction
   )
   {
      direction = 0;

      if(ArraySize(rates) < 12 || atr <= 0.0)
         return 0.0;

      double priorHigh = rates[1].high;
      double priorLow = rates[1].low;

      for(int i = 2; i < 11; i++)
      {
         priorHigh = MathMax(priorHigh, rates[i].high);
         priorLow = MathMin(priorLow, rates[i].low);
      }

      double latestClose = rates[0].close;
      double excess = 0.0;

      if(latestClose > priorHigh)
      {
         direction = 1;
         excess = latestClose - priorHigh;
      }
      else if(latestClose < priorLow)
      {
         direction = -1;
         excess = priorLow - latestClose;
      }

      if(excess <= 0.0)
      {
         direction = 0;
         return 0.0;
      }

      return Clamp((excess / atr) * 65.0, 0.0, 100.0);
   }

   double CalculateSpreadScore(
      string symbol,
      double atr,
      double &spreadPoints,
      double &spreadAtrRatio
   )
   {
      spreadPoints = 0.0;
      spreadAtrRatio = 0.0;

      MqlTick tick;

      if(!SymbolInfoTick(symbol, tick) ||
         tick.ask <= 0.0 ||
         tick.bid <= 0.0 ||
         tick.ask < tick.bid)
      {
         return 0.0;
      }

      double point = SymbolInfoDouble(symbol, SYMBOL_POINT);

      if(point <= 0.0)
         return 0.0;

      spreadPoints = (tick.ask - tick.bid) / point;

      if(atr > 0.0)
         spreadAtrRatio = (tick.ask - tick.bid) / atr;

      if(spreadAtrRatio <= 0.0)
         return 0.0;

      if(spreadAtrRatio <= 0.015)
         return 100.0;

      if(spreadAtrRatio >= 0.12)
         return 0.0;

      return Clamp(
         100.0 * (0.12 - spreadAtrRatio) / 0.105,
         0.0,
         100.0
      );
   }

   int TrendFromRates(MqlRates &rates[])
   {
      if(ArraySize(rates) < 25)
         return 0;

      double fast = 0.0;
      double slow = 0.0;

      for(int i = 0; i < 5; i++)
      {
         if(!ValidPrice(rates[i].close))
            return 0;

         fast += rates[i].close;
      }

      for(int i = 5; i < 25; i++)
      {
         if(!ValidPrice(rates[i].close))
            return 0;

         slow += rates[i].close;
      }

      fast /= 5.0;
      slow /= 20.0;

      if(fast > slow)
         return 1;

      if(fast < slow)
         return -1;

      return 0;
   }

   int TrendForTimeframe(string symbol, ENUM_TIMEFRAMES timeframe)
   {
      MqlRates rates[];
      ArraySetAsSeries(rates, true);

      if(CopyRates(symbol, timeframe, 1, 25, rates) != 25)
         return 0;

      return TrendFromRates(rates);
   }

   void CalculatePhase(SMarketState &state)
   {
      if(!state.dataValid)
      {
         state.phase = GOLD_PHASE_UNKNOWN;
         return;
      }

      if(state.volatilityRatio >= 2.0)
      {
         state.phase = GOLD_PHASE_UNSTABLE;
         return;
      }

      if(state.volatilityRatio <= 0.65 &&
         MathAbs(state.normalizedMomentum) < 0.25)
      {
         state.phase = GOLD_PHASE_COMPRESSION;
         return;
      }

      if(state.breakoutStrength >= 45.0)
      {
         state.phase = GOLD_PHASE_EMERGENCE;
         return;
      }

      if(state.momentumWeakening && state.reversalRisk >= 55.0)
      {
         state.phase = GOLD_PHASE_EXHAUSTION;
         return;
      }

      if(MathAbs(state.normalizedMomentum) >= 1.0 &&
         state.momentumStrengthening)
      {
         state.phase = GOLD_PHASE_ACCELERATION;
         return;
      }

      if(MathAbs(state.normalizedMomentum) >= 0.35)
      {
         state.phase = GOLD_PHASE_TRENDING;
         return;
      }

      state.phase = GOLD_PHASE_MATURITY;
   }

   void CalculateScores(MqlRates &rates[], SMarketState &state)
   {
      double momentumMagnitude = MathAbs(state.normalizedMomentum);

      double momentumScore = Clamp(
         momentumMagnitude * 55.0,
         0.0,
         100.0
      );

      double trendScore = state.trend == 0 ? 35.0 : 75.0;

      double alignmentScore =
         (double)state.alignedTimeframes * 15.0;

      state.structureScore = Clamp(
         trendScore +
         alignmentScore +
         MathAbs(
            state.bullishPressure - state.bearishPressure
         ) * 0.20,
         0.0,
         100.0
      );

      if(state.volatilityRatio < 0.45 ||
         state.volatilityRatio > 2.5)
      {
         state.volatilityScore = 15.0;
      }
      else if(state.volatilityRatio < 0.65 ||
              state.volatilityRatio > 1.8)
      {
         state.volatilityScore = 55.0;
      }
      else
      {
         state.volatilityScore = 90.0;
      }

      double directionalPressure = MathMax(
         state.bullishPressure,
         state.bearishPressure
      );

      double opposingPressure = MathMin(
         state.bullishPressure,
         state.bearishPressure
      );

      state.reversalRisk = Clamp(
         opposingPressure * 0.65 +
         (state.momentumWeakening ? 20.0 : 0.0) +
         (state.wickRejectionRatio * 20.0),
         0.0,
         100.0
      );

      state.movementWeight = Clamp(
         momentumScore * 0.35 +
         directionalPressure * 0.25 +
         (state.momentumStrengthening ? 15.0 : 0.0) +
         state.breakoutStrength * 0.25,
         0.0,
         100.0
      );

      state.marketScore = Clamp(
         momentumScore * 0.25 +
         state.structureScore * 0.25 +
         state.volatilityScore * 0.15 +
         state.spreadScore * 0.15 +
         state.dataQualityScore * 0.10 +
         directionalPressure * 0.10 -
         state.reversalRisk * 0.10,
         0.0,
         100.0
      );

      if(state.marketScore >= 90.0)
         state.marketGrade = 5;
      else if(state.marketScore >= 80.0)
         state.marketGrade = 4;
      else if(state.marketScore >= 65.0)
         state.marketGrade = 3;
      else if(state.marketScore >= 50.0)
         state.marketGrade = 2;
      else
         state.marketGrade = 1;
   }

public:

   double ATR(
      string symbol,
      ENUM_TIMEFRAMES timeframe,
      int period
   )
   {
      if(symbol == "" || period < 2 || period > 200)
         return 0.0;

      MqlRates rates[];
      ArraySetAsSeries(rates, true);

      int copied = CopyRates(
         symbol,
         timeframe,
         1,
         period + 1,
         rates
      );

      if(copied < period + 1)
         return 0.0;

      return ATRFromRates(rates, period);
   }

   int Trend(string symbol, ENUM_TIMEFRAMES timeframe)
   {
      if(symbol == "")
         return 0;

      return TrendForTimeframe(symbol, timeframe);
   }

   bool Analyze(
      string symbol,
      ENUM_TIMEFRAMES timeframe,
      SMarketState &state
   )
   {
      ResetState(state);

      if(symbol == "" || !SymbolSelect(symbol, true))
         return false;

      MqlRates rates[];
      ArraySetAsSeries(rates, true);

      int copied = CopyRates(
         symbol,
         timeframe,
         1,
         32,
         rates
      );

      if(copied < 32)
         return false;

      for(int i = 0; i < 12; i++)
      {
         if(!ValidPrice(rates[i].open) ||
            !ValidPrice(rates[i].high) ||
            !ValidPrice(rates[i].low) ||
            !ValidPrice(rates[i].close) ||
            rates[i].high < rates[i].low)
         )
         {
            return false;
         }
      }

      state.atr = ATRFromRates(rates, 14);

      if(state.atr <= 0.0)
      {
         ResetState(state);
         return false;
      }

      state.averageRange = AverageRange(rates, 1, 10);

      double recentRange = AverageRange(rates, 0, 5);
      double previousRange = AverageRange(rates, 5, 10);

      if(state.averageRange <= 0.0 || recentRange <= 0.0)
      {
         ResetState(state);
         return false;
      }

      state.volatilityRatio = previousRange > 0.0
         ? recentRange / previousRange
         : 1.0;

      if(!MathIsValidNumber(state.volatilityRatio) ||
         state.volatilityRatio <= 0.0)
      {
         state.volatilityRatio = 1.0;
      }

      state.momentum = rates[0].close - rates[4].close;
      state.previousMomentum = rates[4].close - rates[8].close;

      state.normalizedMomentum = state.momentum / state.atr;

      state.trend = TrendFromRates(rates);

      state.trendM5 = TrendForTimeframe(symbol, PERIOD_M5);
      state.trendM15 = TrendForTimeframe(symbol, PERIOD_M15);

      int primaryTrend = state.trend;

      if(primaryTrend != 0 && state.trendM5 == primaryTrend)
         state.alignedTimeframes++;

      if(primaryTrend != 0 && state.trendM15 == primaryTrend)
         state.alignedTimeframes++;

      double currentStrength = MathAbs(state.momentum);
      double previousStrength = MathAbs(state.previousMomentum);

      state.momentumStrengthening =
         currentStrength > previousStrength &&
         currentStrength > 0.0;

      state.momentumWeakening =
         currentStrength < previousStrength;

      double candleRange = rates[0].high - rates[0].low;
      double candleBody = MathAbs(
         rates[0].close - rates[0].open
      );

      if(candleRange > 0.0)
      {
         state.candleBodyRatio = Clamp(
            candleBody / candleRange,
            0.0,
            1.0
         );

         double upperWick =
            rates[0].high -
            MathMax(rates[0].open, rates[0].close);

         double lowerWick =
            MathMin(rates[0].open, rates[0].close) -
            rates[0].low;

         double rejection = state.momentum >= 0.0
            ? upperWick
            : lowerWick;

         state.wickRejectionRatio = Clamp(
            rejection / candleRange,
            0.0,
            1.0
         );
      }

      state.bullishPressure = StructurePressure(rates, true);
      state.bearishPressure = StructurePressure(rates, false);

      state.breakoutStrength = CalculateBreakoutStrength(
         rates,
         state.atr,
         state.breakoutDirection
      );

      state.spreadScore = CalculateSpreadScore(
         symbol,
         state.atr,
         state.spreadPoints,
         state.spreadAtrRatio
      );

      state.dataQualityScore = 100.0;

      if(state.trendM5 == 0)
         state.dataQualityScore -= 15.0;

      if(state.trendM15 == 0)
         state.dataQualityScore -= 15.0;

      if(state.spreadScore <= 0.0)
         state.dataQualityScore -= 20.0;

      if(!MathIsValidNumber(state.normalizedMomentum))
      {
         ResetState(state);
         return false;
      }

      state.dataQualityScore = Clamp(
         state.dataQualityScore,
         0.0,
         100.0
      );

      state.dataValid = true;

      CalculateScores(rates, state);
      CalculatePhase(state);

      return true;
   }

   double NormalizedMomentum(SMarketState &state)
   {
      if(!state.dataValid || state.atr <= 0.0)
         return 0.0;

      return state.momentum / state.atr;
   }

   bool SupportsDirection(
      SMarketState &state,
      ENUM_POSITION_TYPE direction
   )
   {
      if(!state.dataValid)
         return false;

      double momentum = NormalizedMomentum(state);

      if(direction == POSITION_TYPE_BUY)
         return momentum > 0.0 && state.trend >= 0;

      if(direction == POSITION_TYPE_SELL)
         return momentum < 0.0 && state.trend <= 0;

      return false;
   }

   string GradeLabel(int grade)
   {
      if(grade >= 5)
         return "A+";

      if(grade == 4)
         return "A";

      if(grade == 3)
         return "B";

      if(grade == 2)
         return "C";

      if(grade == 1)
         return "D";

      return "UNKNOWN";
   }
};

#endif
