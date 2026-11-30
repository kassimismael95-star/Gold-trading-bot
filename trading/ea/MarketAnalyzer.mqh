
#ifndef GOLD_MARKET_ANALYZER
#define GOLD_MARKET_ANALYZER

// Post-entry market intelligence only.
// This module NEVER generates, filters, delays, or modifies entry signals.
//
// All analysis uses completed candles for stable market assessment.
// Live bid/ask is used only for spread measurement.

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
      if(!MathIsValidNumber(value))
         return minimum;

      return MathMax(minimum, MathMin(maximum, value));
   }

   bool ValidNumber(double value)
   {
      return MathIsValidNumber(value) &&
             value < DBL_MAX &&
             value > -DBL_MAX;
   }

   bool ValidPrice(double value)
   {
      return ValidNumber(value) && value > 0.0;
   }

   bool ValidCandle(MqlRates &candle)
   {
      if(!ValidPrice(candle.open) ||
         !ValidPrice(candle.high) ||
         !ValidPrice(candle.low) ||
         !ValidPrice(candle.close))
      {
         return false;
      }

      if(candle.high < candle.low)
         return false;

      if(candle.high < candle.open ||
         candle.high < candle.close)
      {
         return false;
      }

      if(candle.low > candle.open ||
         candle.low > candle.close)
      {
         return false;
      }

      return true;
   }

   double AverageRange(
      MqlRates &rates[],
      int start,
      int count
   )
   {
      int available = ArraySize(rates);

      if(count <= 0 ||
         start < 0 ||
         start + count > available)
      {
         return 0.0;
      }

      double total = 0.0;

      for(int i = start; i < start + count; i++)
      {
         if(!ValidCandle(rates[i]))
            return 0.0;

         double range = rates[i].high - rates[i].low;

         if(!ValidNumber(range) || range < 0.0)
            return 0.0;

         total += range;
      }

      if(!ValidNumber(total))
         return 0.0;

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

   double ATRFromRates(
      MqlRates &rates[],
      int period
   )
   {
      if(period < 2 ||
         ArraySize(rates) < period + 1)
      {
         return 0.0;
      }

      double total = 0.0;

      for(int i = 0; i < period; i++)
      {
         if(!ValidCandle(rates[i]) ||
            !ValidPrice(rates[i + 1].close))
         {
            return 0.0;
         }

         double highLow =
            rates[i].high - rates[i].low;

         double highPreviousClose =
            MathAbs(rates[i].high - rates[i + 1].close);

         double lowPreviousClose =
            MathAbs(rates[i].low - rates[i + 1].close);

         double trueRange = MathMax(
            highLow,
            MathMax(
               highPreviousClose,
               lowPreviousClose
            )
         );

         if(!ValidNumber(trueRange) ||
            trueRange <= 0.0)
         {
            return 0.0;
         }

         total += trueRange;
      }

      if(!ValidNumber(total))
         return 0.0;

      return total / (double)period;
   }

   double StructurePressure(
      MqlRates &rates[],
      bool bullish
   )
   {
      if(ArraySize(rates) < 6)
         return 0.0;

      int directionalCandles = 0;
      int progressiveCloses = 0;
      int strongCandles = 0;

      for(int i = 0; i < 5; i++)
      {
         if(!ValidCandle(rates[i]) ||
            !ValidPrice(rates[i + 1].close))
         {
            return 0.0;
         }

         bool directional = bullish
            ? rates[i].close > rates[i].open
            : rates[i].close < rates[i].open;

         if(directional)
            directionalCandles++;

         bool progressive = bullish
            ? rates[i].close > rates[i + 1].close
            : rates[i].close < rates[i + 1].close;

         if(progressive)
            progressiveCloses++;

         double range =
            rates[i].high - rates[i].low;

         if(range > 0.0)
         {
            double body =
               MathAbs(rates[i].close - rates[i].open);

            double bodyRatio = body / range;

            if(directional && bodyRatio >= 0.60)
               strongCandles++;
         }
      }

      double score =
         directionalCandles * 10.0 +
         progressiveCloses * 8.0 +
         strongCandles * 2.0;

      return Clamp(score, 0.0, 100.0);
   }

   double CalculateBreakoutStrength(
      MqlRates &rates[],
      double atr,
      int &direction
   )
   {
      direction = 0;

      if(ArraySize(rates) < 12 ||
         !ValidNumber(atr) ||
         atr <= 0.0)
      {
         return 0.0;
      }

      // Compare the latest completed candle against
      // the preceding ten completed candles.

      double priorHigh = rates[1].high;
      double priorLow = rates[1].low;

      for(int i = 2; i < 11; i++)
      {
         if(!ValidCandle(rates[i]))
            return 0.0;

         priorHigh = MathMax(priorHigh, rates[i].high);
         priorLow = MathMin(priorLow, rates[i].low);
      }

      if(!ValidCandle(rates[0]))
         return 0.0;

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
      else
      {
         return 0.0;
      }

      if(excess <= 0.0)
      {
         direction = 0;
         return 0.0;
      }

      double candleRange =
         rates[0].high - rates[0].low;

      double body =
         MathAbs(rates[0].close - rates[0].open);

      if(candleRange <= 0.0)
      {
         direction = 0;
         return 0.0;
      }

      double bodyRatio = body / candleRange;

      double directionalBody = direction == 1
         ? rates[0].close - rates[0].open
         : rates[0].open - rates[0].close;

      // A candle closing outside the previous range
      // in the breakout direction is stronger evidence
      // than a candle with a large opposing body.

      double bodyQuality = directionalBody > 0.0
         ? Clamp(bodyRatio, 0.0, 1.0)
         : 0.0;

      double distanceScore =
         Clamp((excess / atr) * 65.0, 0.0, 100.0);

      double strength =
         distanceScore * 0.70 +
         bodyQuality * 30.0;

      return Clamp(strength, 0.0, 100.0);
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

      if(!SymbolInfoTick(symbol, tick))
         return 0.0;

      if(!ValidPrice(tick.ask) ||
         !ValidPrice(tick.bid) ||
         tick.ask < tick.bid)
      {
         return 0.0;
      }

      double point =
         SymbolInfoDouble(symbol, SYMBOL_POINT);

      if(!ValidNumber(point) || point <= 0.0)
         return 0.0;

      double spread = tick.ask - tick.bid;

      spreadPoints = spread / point;

      if(atr > 0.0)
         spreadAtrRatio = spread / atr;

      if(!ValidNumber(spreadPoints) ||
         !ValidNumber(spreadAtrRatio))
      {
         spreadPoints = 0.0;
         spreadAtrRatio = 0.0;
         return 0.0;
      }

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

      // Recent five completed candles.
      for(int i = 0; i < 5; i++)
      {
         if(!ValidPrice(rates[i].close))
            return 0;

         fast += rates[i].close;
      }

      // Previous twenty completed candles.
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

   int TrendForTimeframe(
      string symbol,
      ENUM_TIMEFRAMES timeframe
   )
   {
      MqlRates rates[];
      ArraySetAsSeries(rates, true);

      int copied = CopyRates(
         symbol,
         timeframe,
         1,
         25,
         rates
      );

      if(copied != 25)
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

      // Extremely abnormal range expansion.
      if(state.volatilityRatio >= 2.0)
      {
         state.phase = GOLD_PHASE_UNSTABLE;
         return;
      }

      // Quiet market with very little directional movement.
      if(state.volatilityRatio <= 0.65 &&
         MathAbs(state.normalizedMomentum) < 0.25)
      {
         state.phase = GOLD_PHASE_COMPRESSION;
         return;
      }

      // Strong directional breakout.
      if(state.breakoutStrength >= 45.0)
      {
         state.phase = GOLD_PHASE_EMERGENCE;
         return;
      }

      // Weakening movement combined with rejection risk.
      if(state.momentumWeakening &&
         state.reversalRisk >= 55.0)
      {
         state.phase = GOLD_PHASE_EXHAUSTION;
         return;
      }

      // Strongening directional movement.
      if(MathAbs(state.normalizedMomentum) >= 1.0 &&
         state.momentumStrengthening)
      {
         state.phase = GOLD_PHASE_ACCELERATION;
         return;
      }

      // Established directional market.
      if(MathAbs(state.normalizedMomentum) >= 0.35)
      {
         state.phase = GOLD_PHASE_TRENDING;
         return;
      }

      state.phase = GOLD_PHASE_MATURITY;
   }

   void CalculateScores(SMarketState &state)
   {
      double momentumMagnitude =
         MathAbs(state.normalizedMomentum);

      double momentumScore = Clamp(
         momentumMagnitude * 55.0,
         0.0,
         100.0
      );

      double trendScore =
         state.trend == 0 ? 35.0 : 75.0;

      double alignmentScore =
         (double)state.alignedTimeframes * 15.0;

      double pressureDifference = MathAbs(
         state.bullishPressure -
         state.bearishPressure
      );

      state.structureScore = Clamp(
         trendScore +
         alignmentScore +
         pressureDifference * 0.20,
         0.0,
         100.0
      );

      // Volatility quality is not the same as volatility size.
      // Extremely quiet or extremely violent conditions
      // receive lower quality scores.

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

      double weakeningPenalty =
         state.momentumWeakening ? 20.0 : 0.0;

      double rejectionPenalty =
         state.wickRejectionRatio * 20.0;

      state.reversalRisk = Clamp(
         opposingPressure * 0.65 +
         weakeningPenalty +
         rejectionPenalty,
         0.0,
         100.0
      );

      // Movement strength and market quality are separate.
      // A market can move strongly while still being risky.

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

   // ---------------------------------------------------------
   // ATR
   // ---------------------------------------------------------

   double ATR(
      string symbol,
      ENUM_TIMEFRAMES timeframe,
      int period
   )
   {
      if(symbol == "" ||
         period < 2 ||
         period > 200)
      {
         return 0.0;
      }

      if(!SymbolSelect(symbol, true))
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

   // ---------------------------------------------------------
   // Trend
   // ---------------------------------------------------------

   int Trend(
      string symbol,
      ENUM_TIMEFRAMES timeframe
   )
   {
      if(symbol == "" ||
         !SymbolSelect(symbol, true))
      {
         return 0;
      }

      return TrendForTimeframe(symbol, timeframe);
   }

   // ---------------------------------------------------------
   // Complete market analysis
   // ---------------------------------------------------------

   bool Analyze(
      string symbol,
      ENUM_TIMEFRAMES timeframe,
      SMarketState &state
   )
   {
      ResetState(state);

      if(symbol == "" ||
         !SymbolSelect(symbol, true))
      {
         return false;
      }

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

      // Validate all candles used by this analysis.
      for(int i = 0; i < 32; i++)
      {
         if(!ValidCandle(rates[i]))
            return false;
      }

      state.atr = ATRFromRates(rates, 14);

      if(state.atr <= 0.0 ||
         !ValidNumber(state.atr))
      {
         ResetState(state);
         return false;
      }

      state.averageRange = AverageRange(
         rates,
         1,
         10
      );

      double recentRange = AverageRange(
         rates,
         0,
         5
      );

      double previousRange = AverageRange(
         rates,
         5,
         10
      );

      if(state.averageRange <= 0.0 ||
         recentRange <= 0.0 ||
         previousRange <= 0.0)
      {
         ResetState(state);
         return false;
      }

      state.volatilityRatio =
         recentRange / previousRange;

      if(!ValidNumber(state.volatilityRatio) ||
         state.volatilityRatio <= 0.0)
      {
         ResetState(state);
         return false;
      }

      // Directional movement over two consecutive windows.
      state.momentum =
         rates[0].close - rates[4].close;

      state.previousMomentum =
         rates[4].close - rates[8].close;

      state.normalizedMomentum =
         state.momentum / state.atr;

      if(!ValidNumber(state.normalizedMomentum))
      {
         ResetState(state);
         return false;
      }

      // Primary timeframe and higher-timeframe context.
      state.trend = TrendFromRates(rates);

      state.trendM5 = TrendForTimeframe(
         symbol,
         PERIOD_M5
      );

      state.trendM15 = TrendForTimeframe(
         symbol,
         PERIOD_M15
      );

      int primaryTrend = state.trend;

      if(primaryTrend != 0 &&
         state.trendM5 == primaryTrend)
      {
         state.alignedTimeframes++;
      }

      if(primaryTrend != 0 &&
         state.trendM15 == primaryTrend)
      {
         state.alignedTimeframes++;
      }

      // Momentum strengthening or weakening.
      double currentStrength =
         MathAbs(state.momentum);

      double previousStrength =
         MathAbs(state.previousMomentum);

      state.momentumStrengthening =
         currentStrength > previousStrength &&
         currentStrength > 0.0;

      state.momentumWeakening =
         currentStrength < previousStrength;

      // Candle anatomy and rejection.
      double candleRange =
         rates[0].high - rates[0].low;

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

         // Rejection is measured against the direction
         // of the recent momentum.

         double rejection = state.momentum >= 0.0
            ? upperWick
            : lowerWick;

         state.wickRejectionRatio = Clamp(
            rejection / candleRange,
            0.0,
            1.0
         );
      }

      // Directional candle and close progression pressure.
      state.bullishPressure = StructurePressure(
         rates,
         true
      );

      state.bearishPressure = StructurePressure(
         rates,
         false
      );

      // Breakout assessment.
      state.breakoutStrength = CalculateBreakoutStrength(
         rates,
         state.atr,
         state.breakoutDirection
      );

      // Current execution-cost environment.
      state.spreadScore = CalculateSpreadScore(
         symbol,
         state.atr,
         state.spreadPoints,
         state.spreadAtrRatio
      );

      // Data quality reflects the availability of context.
      state.dataQualityScore = 100.0;

      if(state.trend == 0)
         state.dataQualityScore -= 10.0;

      if(state.trendM5 == 0)
         state.dataQualityScore -= 15.0;

      if(state.trendM15 == 0)
         state.dataQualityScore -= 15.0;

      if(state.spreadScore <= 0.0)
         state.dataQualityScore -= 20.0;

      if(!ValidNumber(state.momentum) ||
         !ValidNumber(state.previousMomentum) ||
         !ValidNumber(state.normalizedMomentum))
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

      // Final market intelligence.
      CalculateScores(state);
      CalculatePhase(state);

      return true;
   }

   // ---------------------------------------------------------
   // Normalized momentum
   // ---------------------------------------------------------

   double NormalizedMomentum(SMarketState &state)
   {
      if(!state.dataValid ||
         state.atr <= 0.0)
      {
         return 0.0;
      }

      return state.momentum / state.atr;
   }

   // ---------------------------------------------------------
   // Directional market support
   // ---------------------------------------------------------

   bool SupportsDirection(
      SMarketState &state,
      ENUM_POSITION_TYPE direction
   )
   {
      if(!state.dataValid)
         return false;

      double momentum = NormalizedMomentum(state);

      if(direction == POSITION_TYPE_BUY)
      {
         return momentum > 0.0 &&
                state.trend >= 0;
      }

      if(direction == POSITION_TYPE_SELL)
      {
         return momentum < 0.0 &&
                state.trend <= 0;
      }

      return false;
   }

   // ---------------------------------------------------------
   // Market grade label
   // ---------------------------------------------------------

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
