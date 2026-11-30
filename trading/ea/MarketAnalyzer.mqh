
#ifndef GOLD_MARKET_ANALYZER
#define GOLD_MARKET_ANALYZER

// =============================================================
// GOLD SCALPER AI - POST-ENTRY MARKET INTELLIGENCE
//
// This module analyzes market conditions after an entry.
// It does not generate, filter, delay, or change entries.
//
// Capabilities:
// - ATR and volatility regime
// - Weighted directional momentum
// - Bullish and bearish pressure
// - Market structure
// - Breakout detection
// - M1/M5/M15 trend alignment
// - Reversal risk
// - Market grading and phase recognition
// - Data quality assessment
// - Explicit multi-timeframe data availability
// =============================================================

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
   // Compatibility fields
   double atr;
   double averageRange;
   double volatilityRatio;
   double momentum;
   double previousMomentum;
   int trend;
   bool momentumStrengthening;
   bool momentumWeakening;
   bool dataValid;

   // Market intelligence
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

   // Explicit history availability.
   // Available + trend 0 means a valid neutral reading.
   // Unavailable means the timeframe could not be analyzed.
   bool trendM5Available;
   bool trendM15Available;

   ENUM_GOLD_MARKET_PHASE phase;
};

class CMarketAnalyzer
{
private:

   // ---------------------------------------------------------
   // NUMERIC SAFETY
   // ---------------------------------------------------------

   double Clamp(
      double value,
      double minimum,
      double maximum
   )
   {
      if(!MathIsValidNumber(value))
         return minimum;

      return MathMax(
         minimum,
         MathMin(maximum,value)
      );
   }

   bool ValidNumber(double value)
   {
      return (
         MathIsValidNumber(value) &&
         value < DBL_MAX &&
         value > -DBL_MAX
      );
   }

   bool ValidPrice(double value)
   {
      return ValidNumber(value) && value > 0.0;
   }

   bool ValidCandle(MqlRates &candle)
   {
      if(
         !ValidPrice(candle.open) ||
         !ValidPrice(candle.high) ||
         !ValidPrice(candle.low) ||
         !ValidPrice(candle.close)
      )
         return false;

      if(candle.high < candle.low)
         return false;

      if(
         candle.high < candle.open ||
         candle.high < candle.close
      )
         return false;

      if(
         candle.low > candle.open ||
         candle.low > candle.close
      )
         return false;

      return true;
   }

   // ---------------------------------------------------------
   // STATE INITIALIZATION
   // ---------------------------------------------------------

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

      state.trendM5Available = false;
      state.trendM15Available = false;

      state.phase = GOLD_PHASE_UNKNOWN;
   }

   // ---------------------------------------------------------
   // CANDLE DATA
   // ---------------------------------------------------------

   bool LoadRates(
      string symbol,
      ENUM_TIMEFRAMES timeframe,
      int count,
      MqlRates &rates[]
   )
   {
      if(symbol == "" || count < 2)
         return false;

      ArraySetAsSeries(rates,true);

      ResetLastError();

      int copied = CopyRates(
         symbol,
         timeframe,
         1,
         count,
         rates
      );

      if(copied < count)
         return false;

      for(int i=0; i<count; i++)
      {
         if(!ValidCandle(rates[i]))
            return false;
      }

      return true;
   }

   double CandleRange(MqlRates &candle)
   {
      return candle.high-candle.low;
   }

   double CandleBody(MqlRates &candle)
   {
      return MathAbs(candle.close-candle.open);
   }

   double UpperWick(MqlRates &candle)
   {
      return candle.high-
             MathMax(candle.open,candle.close);
   }

   double LowerWick(MqlRates &candle)
   {
      return MathMin(candle.open,candle.close)-
             candle.low;
   }

   // ---------------------------------------------------------
   // TRUE RANGE AND ATR
   // ---------------------------------------------------------

   double TrueRange(
      MqlRates &current,
      MqlRates &previous
   )
   {
      double highLow =
         current.high-current.low;

      double highPrevious =
         MathAbs(current.high-previous.close);

      double lowPrevious =
         MathAbs(current.low-previous.close);

      return MathMax(
         highLow,
         MathMax(highPrevious,lowPrevious)
      );
   }

   double ATRFromRates(
      MqlRates &rates[],
      int period
   )
   {
      int available=ArraySize(rates);

      if(period<2 || available<period+1)
         return 0.0;

      double total=0.0;

      for(int i=0; i<period; i++)
      {
         if(
            !ValidCandle(rates[i]) ||
            !ValidPrice(rates[i+1].close)
         )
            return 0.0;

         double range=TrueRange(
            rates[i],
            rates[i+1]
         );

         if(!ValidNumber(range) || range<=0.0)
            return 0.0;

         total+=range;
      }

      if(!ValidNumber(total))
         return 0.0;

      return total/(double)period;
   }

   // ---------------------------------------------------------
   // AVERAGE RANGE
   // ---------------------------------------------------------

   double AverageRange(
      MqlRates &rates[],
      int start,
      int count
   )
   {
      int available=ArraySize(rates);

      if(
         count<=0 ||
         start<0 ||
         start+count>available
      )
         return 0.0;

      double total=0.0;

      for(int i=start; i<start+count; i++)
      {
         if(!ValidCandle(rates[i]))
            return 0.0;

         total+=CandleRange(rates[i]);
      }

      if(!ValidNumber(total))
         return 0.0;

      return total/(double)count;
   }

   // ---------------------------------------------------------
   // DIRECTIONAL TREND
   // ---------------------------------------------------------

   double WeightedAverageClose(
      MqlRates &rates[],
      int start,
      int count
   )
   {
      int available=ArraySize(rates);

      if(
         count<=0 ||
         start<0 ||
         start+count>available
      )
         return 0.0;

      double total=0.0;
      double weights=0.0;

      for(int i=start; i<start+count; i++)
      {
         if(!ValidPrice(rates[i].close))
            return 0.0;

         double weight=(double)(start+count-i);

         total+=rates[i].close*weight;
         weights+=weight;
      }

      if(weights<=0.0)
         return 0.0;

      return total/weights;
   }

   int TrendFromRates(MqlRates &rates[])
   {
      if(ArraySize(rates)<30)
         return 0;

      double fast=WeightedAverageClose(
         rates,
         0,
         7
      );

      double slow=WeightedAverageClose(
         rates,
         7,
         20
      );

      if(fast<=0.0 || slow<=0.0)
         return 0;

      double latest=rates[0].close;
      double previous=rates[5].close;

      bool risingStructure=latest>previous;
      bool fallingStructure=latest<previous;

      if(fast>slow && risingStructure)
         return 1;

      if(fast<slow && fallingStructure)
         return -1;

      return 0;
   }

   // Returns false only when timeframe data is unavailable
   // or invalid. A valid neutral trend returns true with 0.
   bool GetTrendForTimeframe(
      string symbol,
      ENUM_TIMEFRAMES timeframe,
      int &trend
   )
   {
      trend=0;

      MqlRates rates[];

      if(!LoadRates(
         symbol,
         timeframe,
         30,
         rates
      ))
         return false;

      trend=TrendFromRates(rates);
      return true;
   }

   int TrendForTimeframe(
      string symbol,
      ENUM_TIMEFRAMES timeframe
   )
   {
      int trend=0;

      if(!GetTrendForTimeframe(
         symbol,
         timeframe,
         trend
      ))
         return 0;

      return trend;
   }

   // ---------------------------------------------------------
   // WEIGHTED MOMENTUM
   // ---------------------------------------------------------

   double CalculateMomentum(
      MqlRates &rates[],
      int start,
      int count,
      double atr
   )
   {
      if(
         atr<=0.0 ||
         count<2 ||
         start+count>=ArraySize(rates)
      )
         return 0.0;

      double movement=0.0;
      double totalWeight=0.0;

      for(int i=start; i<start+count; i++)
      {
         double change=
            rates[i].close-rates[i+1].close;

         double weight=(double)(start+count-i);

         movement+=change*weight;
         totalWeight+=weight;
      }

      if(totalWeight<=0.0)
         return 0.0;

      double averageMovement=
         movement/totalWeight;

      return Clamp(
         averageMovement/atr,
         -2.0,
         2.0
      );
   }

   // ---------------------------------------------------------
   // DIRECTIONAL PRESSURE
   // ---------------------------------------------------------

   void CalculatePressure(
      MqlRates &rates[],
      int count,
      double &bullish,
      double &bearish
   )
   {
      bullish=0.0;
      bearish=0.0;

      int available=ArraySize(rates);
      int usable=MathMin(count,available);

      double bullTotal=0.0;
      double bearTotal=0.0;

      for(int i=0; i<usable; i++)
      {
         double range=CandleRange(rates[i]);

         if(range<=0.0)
            continue;

         double body=CandleBody(rates[i]);

         double closeLocation=Clamp(
            (rates[i].close-rates[i].low)/range,
            0.0,
            1.0
         );

         double bodyRatio=Clamp(
            body/range,
            0.0,
            1.0
         );

         double bullishStrength=
            bodyRatio*0.65+
            closeLocation*0.35;

         double bearishStrength=
            bodyRatio*0.65+
            (1.0-closeLocation)*0.35;

         double weight=(double)(usable-i);

         if(rates[i].close>rates[i].open)
         {
            bullTotal+=bullishStrength*weight;
         }
         else if(rates[i].close<rates[i].open)
         {
            bearTotal+=bearishStrength*weight;
         }
      }

      double total=bullTotal+bearTotal;

      if(total<=0.0)
      {
         bullish=50.0;
         bearish=50.0;
         return;
      }

      bullish=Clamp(
         100.0*bullTotal/total,
         0.0,
         100.0
      );

      bearish=Clamp(
         100.0*bearTotal/total,
         0.0,
         100.0
      );
   }

   // ---------------------------------------------------------
   // CANDLE ANATOMY
   // ---------------------------------------------------------

   void CalculateCandleAnatomy(
      MqlRates &rates[],
      double directionalMomentum,
      double &bodyRatio,
      double &rejectionRatio
   )
   {
      bodyRatio=0.0;
      rejectionRatio=0.0;

      int count=MathMin(6,ArraySize(rates));

      double bodyTotal=0.0;
      double rangeTotal=0.0;
      double rejectionTotal=0.0;
      double weightTotal=0.0;

      for(int i=0; i<count; i++)
      {
         double range=CandleRange(rates[i]);

         if(range<=0.0)
            continue;

         double weight=(double)(count-i);

         bodyTotal+=CandleBody(rates[i])*weight;
         rangeTotal+=range*weight;

         double rejection=0.0;

         if(directionalMomentum>=0.0)
            rejection=UpperWick(rates[i]);
         else
            rejection=LowerWick(rates[i]);

         rejectionTotal+=(rejection/range)*weight;
         weightTotal+=weight;
      }

      if(rangeTotal>0.0)
      {
         bodyRatio=Clamp(
            bodyTotal/rangeTotal,
            0.0,
            1.0
         );
      }

      if(weightTotal>0.0)
      {
         rejectionRatio=Clamp(
            rejectionTotal/weightTotal,
            0.0,
            1.0
         );
      }
   }

   // ---------------------------------------------------------
   // MARKET STRUCTURE
   // ---------------------------------------------------------

   double CalculateStructureScore(
      MqlRates &rates[],
      int direction
   )
   {
      if(ArraySize(rates)<12)
         return 50.0;

      int higherHighs=0;
      int higherLows=0;
      int lowerHighs=0;
      int lowerLows=0;

      int comparisons=8;

      for(int i=0; i<comparisons; i++)
      {
         if(rates[i].high>rates[i+1].high)
            higherHighs++;

         if(rates[i].high<rates[i+1].high)
            lowerHighs++;

         if(rates[i].low>rates[i+1].low)
            higherLows++;

         if(rates[i].low<rates[i+1].low)
            lowerLows++;
      }

      double score=50.0;

      if(direction>0)
      {
         score+=
            (double)higherHighs/comparisons*25.0;

         score+=
            (double)higherLows/comparisons*25.0;
      }
      else if(direction<0)
      {
         score+=
            (double)lowerHighs/comparisons*25.0;

         score+=
            (double)lowerLows/comparisons*25.0;
      }
      else
      {
         int mixed=MathMax(
            higherHighs+lowerHighs,
            higherLows+lowerLows
         );

         score=35.0+
               (double)mixed/comparisons*15.0;
      }

      return Clamp(score,0.0,100.0);
   }

   // ---------------------------------------------------------
   // BREAKOUT DETECTION
   // ---------------------------------------------------------

   double CalculateBreakoutStrength(
      MqlRates &rates[],
      double atr,
      int &direction
   )
   {
      direction=0;

      if(ArraySize(rates)<22 || atr<=0.0)
         return 0.0;

      double priorHigh=rates[1].high;
      double priorLow=rates[1].low;

      for(int i=2; i<=20; i++)
      {
         priorHigh=MathMax(
            priorHigh,
            rates[i].high
         );

         priorLow=MathMin(
            priorLow,
            rates[i].low
         );
      }

      double close=rates[0].close;
      double excess=0.0;

      if(close>priorHigh)
      {
         direction=1;
         excess=close-priorHigh;
      }
      else if(close<priorLow)
      {
         direction=-1;
         excess=priorLow-close;
      }
      else
      {
         return 0.0;
      }

      double range=CandleRange(rates[0]);

      if(range<=0.0)
      {
         direction=0;
         return 0.0;
      }

      double body=CandleBody(rates[0]);

      bool bodyAgrees=
         (direction>0 &&
          rates[0].close>rates[0].open) ||
         (direction<0 &&
          rates[0].close<rates[0].open);

      double bodyQuality=bodyAgrees
         ? Clamp(body/range,0.0,1.0)
         : 0.0;

      double closeBeyondRange=Clamp(
         excess/atr,
         0.0,
         1.0
      );

      double closePosition=direction>0
         ? (rates[0].close-rates[0].low)/range
         : (rates[0].high-rates[0].close)/range;

      double strength=
         closeBeyondRange*40.0+
         bodyQuality*30.0+
         closePosition*30.0;

      return Clamp(strength,0.0,100.0);
   }

   // ---------------------------------------------------------
   // SPREAD QUALITY
   // ---------------------------------------------------------

   double CalculateSpreadScore(
      string symbol,
      double atr,
      double &spreadPoints,
      double &spreadAtrRatio
   )
   {
      spreadPoints=0.0;
      spreadAtrRatio=0.0;

      MqlTick tick;

      if(!SymbolInfoTick(symbol,tick))
         return 0.0;

      if(
         !ValidPrice(tick.ask) ||
         !ValidPrice(tick.bid) ||
         tick.ask<tick.bid
      )
         return 0.0;

      double point=SymbolInfoDouble(
         symbol,
         SYMBOL_POINT
      );

      if(point<=0.0)
         return 0.0;

      double spread=tick.ask-tick.bid;

      spreadPoints=spread/point;

      if(atr>0.0)
         spreadAtrRatio=spread/atr;

      if(
         !ValidNumber(spreadAtrRatio) ||
         spreadAtrRatio<0.0
      )
         return 0.0;

      if(spreadAtrRatio<=0.015)
         return 100.0;

      if(spreadAtrRatio>=0.12)
         return 0.0;

      return Clamp(
         100.0*(0.12-spreadAtrRatio)/0.105,
         0.0,
         100.0
      );
   }

   // ---------------------------------------------------------
   // VOLATILITY REGIME
   // ---------------------------------------------------------

   double CalculateVolatilityScore(double ratio)
   {
      if(ratio<=0.0)
         return 0.0;

      if(ratio<0.45)
         return 25.0;

      if(ratio<0.65)
         return 55.0;

      if(ratio<=1.45)
         return 100.0;

      if(ratio<=1.80)
         return 75.0;

      if(ratio<=2.20)
         return 45.0;

      return 15.0;
   }

   // ---------------------------------------------------------
   // REVERSAL RISK
   // ---------------------------------------------------------

   double CalculateReversalRisk(
      SMarketState &state
   )
   {
      double opposingPressure=MathMin(
         state.bullishPressure,
         state.bearishPressure
      );

      double risk=opposingPressure*0.45;

      risk+=state.wickRejectionRatio*22.0;

      if(state.momentumWeakening)
         risk+=12.0;

      // Only use a timeframe as opposing evidence when
      // its history was successfully loaded.
      if(
         state.trendM5Available &&
         state.trendM5!=0 &&
         state.trend!=0 &&
         state.trendM5!=state.trend
      )
         risk+=8.0;

      if(
         state.trendM15Available &&
         state.trendM15!=0 &&
         state.trend!=0 &&
         state.trendM15!=state.trend
      )
         risk+=10.0;

      if(
         state.breakoutDirection!=0 &&
         state.trend!=0 &&
         state.breakoutDirection!=state.trend
      )
         risk+=15.0;

      if(state.volatilityRatio>1.8)
      {
         risk+=(state.volatilityRatio-1.8)*15.0;
      }

      return Clamp(risk,0.0,100.0);
   }

   // ---------------------------------------------------------
   // DATA QUALITY
   // ---------------------------------------------------------

   double CalculateDataQuality(
      SMarketState &state
   )
   {
      double quality=100.0;

      if(state.atr<=0.0)
         quality-=40.0;

      // A valid neutral trend is not a data failure.
      // Missing timeframe history is a data-quality issue.
      if(!state.trendM5Available)
         quality-=12.0;

      if(!state.trendM15Available)
         quality-=12.0;

      if(state.spreadScore<=0.0)
         quality-=20.0;

      if(!ValidNumber(state.normalizedMomentum))
         quality-=30.0;

      if(!ValidNumber(state.volatilityRatio))
         quality-=20.0;

      return Clamp(quality,0.0,100.0);
   }

   // ---------------------------------------------------------
   // MARKET PHASE
   // ---------------------------------------------------------

   void CalculatePhase(SMarketState &state)
   {
      if(!state.dataValid)
      {
         state.phase=GOLD_PHASE_UNKNOWN;
         return;
      }

      if(
         state.volatilityRatio>=2.2 ||
         state.spreadAtrRatio>=0.12 ||
         state.dataQualityScore<45.0
      )
      {
         state.phase=GOLD_PHASE_UNSTABLE;
         return;
      }

      if(
         state.volatilityRatio<=0.60 &&
         MathAbs(state.normalizedMomentum)<0.30 &&
         state.breakoutStrength<20.0
      )
      {
         state.phase=GOLD_PHASE_COMPRESSION;
         return;
      }

      if(
         state.breakoutStrength>=45.0 &&
         state.breakoutDirection!=0
      )
      {
         state.phase=GOLD_PHASE_EMERGENCE;
         return;
      }

      if(
         state.momentumWeakening &&
         state.reversalRisk>=55.0
      )
      {
         state.phase=GOLD_PHASE_EXHAUSTION;
         return;
      }

      if(
         state.momentumStrengthening &&
         MathAbs(state.normalizedMomentum)>=0.65 &&
         state.movementWeight>=60.0
      )
      {
         state.phase=GOLD_PHASE_ACCELERATION;
         return;
      }

      if(
         MathAbs(state.normalizedMomentum)>=0.30 &&
         state.alignedTimeframes>=1
      )
      {
         state.phase=GOLD_PHASE_TRENDING;
         return;
      }

      if(
         state.volatilityRatio>1.45 &&
         state.momentumWeakening
      )
      {
         state.phase=GOLD_PHASE_MATURITY;
         return;
      }

      state.phase=GOLD_PHASE_MATURITY;
   }

   // ---------------------------------------------------------
   // FINAL MARKET SCORING
   // ---------------------------------------------------------

   void CalculateScores(SMarketState &state)
   {
      double momentumMagnitude=Clamp(
         MathAbs(state.normalizedMomentum)/1.5,
         0.0,
         1.0
      );

      double momentumScore=momentumMagnitude*100.0;

      double directionalPressure=MathMax(
         state.bullishPressure,
         state.bearishPressure
      );

      double alignmentScore=
         (double)state.alignedTimeframes/2.0*100.0;

      alignmentScore=Clamp(
         alignmentScore,
         0.0,
         100.0
      );

      state.volatilityScore=
         CalculateVolatilityScore(
            state.volatilityRatio
         );

      state.reversalRisk=
         CalculateReversalRisk(state);

      state.movementWeight=Clamp(
         momentumScore*0.30+
         directionalPressure*0.25+
         state.candleBodyRatio*100.0*0.15+
         state.breakoutStrength*0.20+
         (state.momentumStrengthening ? 10.0 : 0.0),
         0.0,
         100.0
      );

      double rawScore=
         momentumScore*0.18+
         state.structureScore*0.20+
         state.volatilityScore*0.12+
         state.spreadScore*0.12+
         state.dataQualityScore*0.10+
         directionalPressure*0.12+
         alignmentScore*0.16;

      rawScore-=state.reversalRisk*0.15;

      state.marketScore=Clamp(
         rawScore,
         0.0,
         100.0
      );

      if(state.marketScore>=90.0)
         state.marketGrade=5;
      else if(state.marketScore>=80.0)
         state.marketGrade=4;
      else if(state.marketScore>=65.0)
         state.marketGrade=3;
      else if(state.marketScore>=50.0)
         state.marketGrade=2;
      else
         state.marketGrade=1;
   }

public:

   // =========================================================
   // PUBLIC ATR
   // =========================================================

   double ATR(
      string symbol,
      ENUM_TIMEFRAMES timeframe,
      int period
   )
   {
      if(
         symbol=="" ||
         period<2 ||
         period>200
      )
         return 0.0;

      if(!SymbolSelect(symbol,true))
         return 0.0;

      MqlRates rates[];

      ArraySetAsSeries(rates,true);

      int copied=CopyRates(
         symbol,
         timeframe,
         1,
         period+1,
         rates
      );

      if(copied<period+1)
         return 0.0;

      for(int i=0; i<period+1; i++)
      {
         if(!ValidCandle(rates[i]))
            return 0.0;
      }

      return ATRFromRates(rates,period);
   }

   // =========================================================
   // PUBLIC TREND
   // =========================================================

   int Trend(
      string symbol,
      ENUM_TIMEFRAMES timeframe
   )
   {
      if(
         symbol=="" ||
         !SymbolSelect(symbol,true)
      )
         return 0;

      return TrendForTimeframe(
         symbol,
         timeframe
      );
   }

   // =========================================================
   // NORMALIZED MOMENTUM
   // =========================================================

   double NormalizedMomentum(
      SMarketState &state
   )
   {
      if(
         !state.dataValid ||
         state.atr<=0.0
      )
         return 0.0;

      return Clamp(
         state.normalizedMomentum,
         -2.0,
         2.0
      );
   }

   // =========================================================
   // DIRECTIONAL SUPPORT
   // =========================================================

   bool SupportsDirection(
      SMarketState &state,
      ENUM_POSITION_TYPE direction
   )
   {
      if(
         !state.dataValid ||
         state.atr<=0.0
      )
         return false;

      double momentum=NormalizedMomentum(state);

      if(direction==POSITION_TYPE_BUY)
      {
         return (
            momentum>0.0 &&
            state.trend>=0 &&
            state.bullishPressure>=state.bearishPressure
         );
      }

      if(direction==POSITION_TYPE_SELL)
      {
         return (
            momentum<0.0 &&
            state.trend<=0 &&
            state.bearishPressure>=state.bullishPressure
         );
      }

      return false;
   }

   // =========================================================
   // MARKET GRADE
   // =========================================================

   string GradeLabel(int grade)
   {
      if(grade>=5)
         return "A+";

      if(grade==4)
         return "A";

      if(grade==3)
         return "B";

      if(grade==2)
         return "C";

      if(grade==1)
         return "D";

      return "UNKNOWN";
   }

   // =========================================================
   // COMPLETE MARKET ANALYSIS
   // =========================================================

   bool Analyze(
      string symbol,
      ENUM_TIMEFRAMES timeframe,
      SMarketState &state
   )
   {
      ResetState(state);

      if(
         symbol=="" ||
         !SymbolSelect(symbol,true)
      )
         return false;

      // 80 completed candles provide historical context.

      MqlRates rates[];

      if(!LoadRates(
         symbol,
         timeframe,
         80,
         rates
      ))
         return false;

      state.atr=ATRFromRates(
         rates,
         14
      );

      if(
         state.atr<=0.0 ||
         !ValidNumber(state.atr)
      )
         return false;

      // ------------------------------------------------------
      // VOLATILITY REGIME
      // ------------------------------------------------------

      double recentRange=AverageRange(
         rates,
         0,
         10
      );

      double previousRange=AverageRange(
         rates,
         10,
         20
      );

      state.averageRange=AverageRange(
         rates,
         0,
         20
      );

      if(
         recentRange<=0.0 ||
         previousRange<=0.0 ||
         state.averageRange<=0.0
      )
         return false;

      state.volatilityRatio=
         recentRange/previousRange;

      if(
         !ValidNumber(state.volatilityRatio) ||
         state.volatilityRatio<=0.0
      )
         return false;

      // ------------------------------------------------------
      // MOMENTUM
      // ------------------------------------------------------

      state.momentum=CalculateMomentum(
         rates,
         0,
         5,
         state.atr
      );

      state.previousMomentum=CalculateMomentum(
         rates,
         5,
         5,
         state.atr
      );

      state.normalizedMomentum=state.momentum;

      state.momentumStrengthening=
         MathAbs(state.momentum)>
         MathAbs(state.previousMomentum)+0.03;

      state.momentumWeakening=
         MathAbs(state.momentum)+0.03<
         MathAbs(state.previousMomentum);

      // ------------------------------------------------------
      // MAIN TIMEFRAME TREND
      // ------------------------------------------------------

      state.trend=TrendFromRates(rates);

      // ------------------------------------------------------
      // MULTI-TIMEFRAME TREND
      // ------------------------------------------------------
      //
      // If the requested analysis timeframe is M5 or M15,
      // reuse its already-loaded primary trend instead of
      // counting it again as an independent confirmation.
      //
      // For the normal PositionManager M1 call, M5 and M15
      // remain two independent confirmation timeframes.
      // ------------------------------------------------------

      if(timeframe==PERIOD_M5)
      {
         state.trendM5=state.trend;
         state.trendM5Available=true;
      }
      else
      {
         state.trendM5Available=GetTrendForTimeframe(
            symbol,
            PERIOD_M5,
            state.trendM5
         );
      }

      if(timeframe==PERIOD_M15)
      {
         state.trendM15=state.trend;
         state.trendM15Available=true;
      }
      else
      {
         state.trendM15Available=GetTrendForTimeframe(
            symbol,
            PERIOD_M15,
            state.trendM15
         );
      }

      state.alignedTimeframes=0;

      // Do not count the primary timeframe as its own
      // independent confirmation.
      if(
         timeframe!=PERIOD_M5 &&
         state.trendM5Available &&
         state.trend!=0 &&
         state.trendM5==state.trend
      )
      {
         state.alignedTimeframes++;
      }

      if(
         timeframe!=PERIOD_M15 &&
         state.trendM15Available &&
         state.trend!=0 &&
         state.trendM15==state.trend
      )
      {
         state.alignedTimeframes++;
      }

      // ------------------------------------------------------
      // DIRECTIONAL PRESSURE
      // ------------------------------------------------------

      CalculatePressure(
         rates,
         12,
         state.bullishPressure,
         state.bearishPressure
      );

      // ------------------------------------------------------
      // CANDLE ANATOMY
      // ------------------------------------------------------

      CalculateCandleAnatomy(
         rates,
         state.normalizedMomentum,
         state.candleBodyRatio,
         state.wickRejectionRatio
      );

      // ------------------------------------------------------
      // BREAKOUT QUALITY
      // ------------------------------------------------------

      state.breakoutStrength=
         CalculateBreakoutStrength(
            rates,
            state.atr,
            state.breakoutDirection
         );

      // ------------------------------------------------------
      // SPREAD / EXECUTION ENVIRONMENT
      // ------------------------------------------------------

      state.spreadScore=CalculateSpreadScore(
         symbol,
         state.atr,
         state.spreadPoints,
         state.spreadAtrRatio
      );

      // ------------------------------------------------------
      // MARKET STRUCTURE
      // ------------------------------------------------------

      state.structureScore=
         CalculateStructureScore(
            rates,
            state.trend
         );

      // ------------------------------------------------------
      // DATA VALIDATION
      // ------------------------------------------------------

      if(
         !ValidNumber(state.momentum) ||
         !ValidNumber(state.previousMomentum) ||
         !ValidNumber(state.normalizedMomentum) ||
         !ValidNumber(state.spreadAtrRatio) ||
         !ValidNumber(state.structureScore) ||
         !ValidNumber(state.bullishPressure) ||
         !ValidNumber(state.bearishPressure)
      )
      {
         ResetState(state);
         return false;
      }

      // The primary timeframe is valid. Missing M5/M15 data
      // reduces confidence but does not invalidate the
      // primary analysis or cause entry changes.
      state.dataValid=true;

      // ------------------------------------------------------
      // DATA QUALITY
      // ------------------------------------------------------

      state.dataQualityScore=CalculateDataQuality(
         state
      );

      // ------------------------------------------------------
      // FINAL INTELLIGENCE
      // ------------------------------------------------------

      CalculateScores(state);

      CalculatePhase(state);

      return true;
   }
};

#endif
