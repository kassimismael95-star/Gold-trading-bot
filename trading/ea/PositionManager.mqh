
#ifndef GOLD_POSITION_MANAGER
#define GOLD_POSITION_MANAGER

#include <Trade/Trade.mqh>
#include "SignalEngine.mqh"
#include "PositionTracker.mqh"
#include "TrailingStopManager.mqh"
#include "MarketAnalyzer.mqh"
#include "TradeRecovery.mqh"

//+------------------------------------------------------------------+
// GOLD SCALPER AI - POST-ENTRY POSITION INTELLIGENCE
//
// IMPORTANT:
// 1. This class manages existing broker-confirmed positions only.
// 2. It does not generate, filter, delay, or modify entry signals.
// 3. Original entry context is used when it is available and verified.
// 4. Missing context never results in fabricated R-multiples.
// 5. Broker position state remains authoritative.
// 6. Position state is persisted by account and position identifier.
//+------------------------------------------------------------------+

class CPositionManager
{
private:
   CPositionTracker       tracker;
   CTrailingStopManager   trailing;
   CMarketAnalyzer        market;
   CTradeRecovery         recovery;

   // ---------------------------------------------------------------
   // GENERAL HELPERS
   // ---------------------------------------------------------------

   double ClampValue(double value,double minimum,double maximum)
   {
      return MathMax(minimum,MathMin(maximum,value));
   }

   bool IsBuy(ENUM_POSITION_TYPE direction)
   {
      return direction==POSITION_TYPE_BUY;
   }

   bool IsValidNumber(double value)
   {
      return MathIsValidNumber(value) &&
             value<DBL_MAX &&
             value>-DBL_MAX;
   }

   int VolumePrecision(string symbol)
   {
      double step=SymbolInfoDouble(symbol,SYMBOL_VOLUME_STEP);

      if(step>=1.0)   return 0;
      if(step>=0.1)   return 1;
      if(step>=0.01)  return 2;
      if(step>=0.001) return 3;

      return 4;
   }

   double MinimumStopDistance(string symbol)
   {
      double point=SymbolInfoDouble(symbol,SYMBOL_POINT);

      if(point<=0.0)
         return 0.0;

      long stopsLevel=
         SymbolInfoInteger(symbol,SYMBOL_TRADE_STOPS_LEVEL);

      long freezeLevel=
         SymbolInfoInteger(symbol,SYMBOL_TRADE_FREEZE_LEVEL);

      long required=(long)MathMax(stopsLevel,freezeLevel);

      return (double)required*point;
   }

   bool IsHedgingAccount()
   {
      ENUM_ACCOUNT_MARGIN_MODE mode=
         (ENUM_ACCOUNT_MARGIN_MODE)
         AccountInfoInteger(ACCOUNT_MARGIN_MODE);

      return mode==ACCOUNT_MARGIN_MODE_RETAIL_HEDGING;
   }

   // ---------------------------------------------------------------
   // PERSISTENT PER-POSITION STATE
   // ---------------------------------------------------------------

   string StateKey(
      long accountId,
      ulong positionIdentifier,
      string suffix
   )
   {
      return "GPM"+
             (string)accountId+"_"+
             (string)positionIdentifier+"_"+
             suffix;
   }

   double LoadNumber(
      long accountId,
      ulong positionIdentifier,
      string suffix,
      double fallback
   )
   {
      string key=StateKey(
         accountId,
         positionIdentifier,
         suffix
      );

      if(!GlobalVariableCheck(key))
         return fallback;

      double value=GlobalVariableGet(key);

      if(!IsValidNumber(value))
         return fallback;

      return value;
   }

   void SaveNumber(
      long accountId,
      ulong positionIdentifier,
      string suffix,
      double value
   )
   {
      if(!IsValidNumber(value))
         return;

      GlobalVariableSet(
         StateKey(accountId,positionIdentifier,suffix),
         value
      );
   }

   bool LoadFlag(
      long accountId,
      ulong positionIdentifier,
      string suffix
   )
   {
      return LoadNumber(
         accountId,
         positionIdentifier,
         suffix,
         0.0
      )>0.5;
   }

   void SaveFlag(
      long accountId,
      ulong positionIdentifier,
      string suffix,
      bool value
   )
   {
      SaveNumber(
         accountId,
         positionIdentifier,
         suffix,
         value ? 1.0 : 0.0
      );
   }

   // ---------------------------------------------------------------
   // ORIGINAL ENTRY CONTEXT VALIDATION
   // ---------------------------------------------------------------

   bool ContextMatchesPosition(
      SOriginalEntryContext &context,
      SManagedPositionSnapshot &snapshot,
      long accountId
   )
   {
      if(!context.valid)
         return false;

      if((long)context.accountId!=accountId)
         return false;

      if((ulong)context.positionIdentifier!=snapshot.identifier)
         return false;

      if(context.entryPrice<=0.0)
         return false;

      if(context.initialVolume<=0.0)
         return false;

      if(
         context.side==ORDER_TYPE_BUY &&
         snapshot.direction!=POSITION_TYPE_BUY
      )
         return false;

      if(
         context.side==ORDER_TYPE_SELL &&
         snapshot.direction!=POSITION_TYPE_SELL
      )
         return false;

      return true;
   }

   bool LoadVerifiedContext(
      long accountId,
      SManagedPositionSnapshot &snapshot,
      SOriginalEntryContext &context
   )
   {
      ZeroMemory(context);

      bool loaded=recovery.LoadEntryContext(
         accountId,
         snapshot.identifier,
         context
      );

      if(
         loaded &&
         ContextMatchesPosition(context,snapshot,accountId)
      )
         return true;

      ZeroMemory(context);

      bool recovered=
         recovery.RecoverEntryContextFromHistory(
            accountId,
            snapshot.identifier,
            snapshot.magic,
            snapshot.symbol,
            context
         );

      if(
         recovered &&
         ContextMatchesPosition(context,snapshot,accountId)
      )
         return true;

      ZeroMemory(context);
      return false;
   }

   // ---------------------------------------------------------------
   // BROKER-CONFIRMED POSITION MODIFICATION
   // ---------------------------------------------------------------

   bool ConfirmPositionModification(
      ulong ticket,
      double expectedSL,
      double expectedTP,
      string symbol
   )
   {
      if(!PositionSelectByTicket(ticket))
         return false;

      if(PositionGetString(POSITION_SYMBOL)!=symbol)
         return false;

      double point=SymbolInfoDouble(symbol,SYMBOL_POINT);

      if(point<=0.0)
         point=0.00001;

      double actualSL=PositionGetDouble(POSITION_SL);
      double actualTP=PositionGetDouble(POSITION_TP);

      double tolerance=point*2.0;

      bool slMatches=
         expectedSL<=0.0
         ? actualSL<=0.0
         : MathAbs(actualSL-expectedSL)<=tolerance;

      bool tpMatches=
         expectedTP<=0.0
         ? actualTP<=0.0
         : MathAbs(actualTP-expectedTP)<=tolerance;

      return slMatches && tpMatches;
   }

   bool ImproveStop(
      CTrade &trade,
      SManagedPositionSnapshot &snapshot,
      double proposedSL
   )
   {
      if(proposedSL<=0.0 || !IsValidNumber(proposedSL))
         return false;

      string symbol=snapshot.symbol;

      double point=SymbolInfoDouble(symbol,SYMBOL_POINT);
      int digits=(int)SymbolInfoInteger(symbol,SYMBOL_DIGITS);

      if(point<=0.0)
         return false;

      MqlTick tick;

      if(!SymbolInfoTick(symbol,tick))
         return false;

      double minimumDistance=MinimumStopDistance(symbol);

      proposedSL=NormalizeDouble(proposedSL,digits);

      if(IsBuy(snapshot.direction))
      {
         if(proposedSL>=tick.bid-minimumDistance)
            return false;

         // A buy stop may only move upward.
         if(
            snapshot.stopLoss>0.0 &&
            proposedSL<=snapshot.stopLoss+point*0.5
         )
            return false;
      }
      else
      {
         if(proposedSL<=tick.ask+minimumDistance)
            return false;

         // A sell stop may only move downward.
         if(
            snapshot.stopLoss>0.0 &&
            proposedSL>=snapshot.stopLoss-point*0.5
         )
            return false;
      }

      double oldTP=snapshot.takeProfit;

      bool requestOK=trade.PositionModify(
         snapshot.ticket,
         proposedSL,
         oldTP
      );

      uint retcode=trade.ResultRetcode();

      if(
         !requestOK ||
         (
            retcode!=TRADE_RETCODE_DONE &&
            retcode!=TRADE_RETCODE_NO_CHANGES
         )
      )
      {
         Print(
            "PositionManager: SL modification rejected. Ticket=",
            snapshot.ticket,
            " Retcode=",retcode,
            " ",trade.ResultRetcodeDescription()
         );

         return false;
      }

      if(!ConfirmPositionModification(
         snapshot.ticket,
         proposedSL,
         oldTP,
         symbol
      ))
      {
         Print(
            "PositionManager: SL change not confirmed by broker. Ticket=",
            snapshot.ticket
         );

         return false;
      }

      Print(
         "PositionManager: protective SL confirmed. Ticket=",
         snapshot.ticket,
         " SL=",DoubleToString(proposedSL,digits)
      );

      snapshot.stopLoss=proposedSL;
      return true;
   }

   // ---------------------------------------------------------------
   // ORIGINAL RISK AND PROFIT MEASUREMENT
   // ---------------------------------------------------------------

   double InitialRisk(SOriginalEntryContext &context)
   {
      if(
         context.entryPrice<=0.0 ||
         context.initialStopLoss<=0.0
      )
         return 0.0;

      double risk=MathAbs(
         context.entryPrice-context.initialStopLoss
      );

      if(!IsValidNumber(risk) || risk<=0.0)
         return 0.0;

      return risk;
   }

   double CurrentProfitR(
      SManagedPositionSnapshot &snapshot,
      SOriginalEntryContext &context,
      double initialRisk
   )
   {
      if(initialRisk<=0.0)
         return 0.0;

      double movement=
         IsBuy(snapshot.direction)
         ? snapshot.currentPrice-context.entryPrice
         : context.entryPrice-snapshot.currentPrice;

      return movement/initialRisk;
   }

   // ---------------------------------------------------------------
   // PEAK PROFIT TRACKING
   // ---------------------------------------------------------------

   double UpdatePeakPrice(
      SManagedPositionSnapshot &snapshot,
      long accountId
   )
   {
      double initialPeak=snapshot.openPrice;

      double peak=LoadNumber(
         accountId,
         snapshot.identifier,
         "PEAKPX",
         initialPeak
      );

      if(peak<=0.0)
         peak=initialPeak;

      if(IsBuy(snapshot.direction))
      {
         if(snapshot.currentPrice>peak)
            peak=snapshot.currentPrice;
      }
      else
      {
         if(snapshot.currentPrice<peak)
            peak=snapshot.currentPrice;
      }

      SaveNumber(
         accountId,
         snapshot.identifier,
         "PEAKPX",
         peak
      );

      return peak;
   }

   double FavorableDistance(
      SManagedPositionSnapshot &snapshot,
      SOriginalEntryContext &context,
      double peakPrice
   )
   {
      if(IsBuy(snapshot.direction))
         return MathMax(0.0,peakPrice-context.entryPrice);

      return MathMax(0.0,context.entryPrice-peakPrice);
   }

   double PeakProfitR(
      SManagedPositionSnapshot &snapshot,
      SOriginalEntryContext &context,
      double initialRisk,
      double peakPrice
   )
   {
      if(initialRisk<=0.0)
         return 0.0;

      return FavorableDistance(
         snapshot,
         context,
         peakPrice
      )/initialRisk;
   }

   // ---------------------------------------------------------------
   // DIRECTIONAL MARKET EVIDENCE
   // ---------------------------------------------------------------

   double DirectionalMomentum(
      SMarketState &state,
      ENUM_POSITION_TYPE direction
   )
   {
      double value=state.normalizedMomentum;

      if(!IsBuy(direction))
         value=-value;

      return value;
   }

   double DirectionalPressure(
      SMarketState &state,
      ENUM_POSITION_TYPE direction
   )
   {
      if(IsBuy(direction))
         return state.bullishPressure;

      return state.bearishPressure;
   }

   double OpposingPressure(
      SMarketState &state,
      ENUM_POSITION_TYPE direction
   )
   {
      if(IsBuy(direction))
         return state.bearishPressure;

      return state.bullishPressure;
   }

   // This is an evidence score, not a probability of winning.
   double PositionHealthScore(
      SMarketState &state,
      ENUM_POSITION_TYPE direction
   )
   {
      if(!state.dataValid)
         return 0.0;

      double momentum=DirectionalMomentum(state,direction);

      double momentumScore=
         ClampValue((momentum+1.0)*50.0,0.0,100.0);

      double primaryTrend=
         state.trend==0
         ? 50.0
         : (
            (IsBuy(direction) && state.trend>0) ||
            (!IsBuy(direction) && state.trend<0)
            ? 100.0 : 0.0
         );

      double m5Trend=
         state.trendM5==0
         ? 50.0
         : (
            (IsBuy(direction) && state.trendM5>0) ||
            (!IsBuy(direction) && state.trendM5<0)
            ? 100.0 : 0.0
         );

      double m15Trend=
         state.trendM15==0
         ? 50.0
         : (
            (IsBuy(direction) && state.trendM15>0) ||
            (!IsBuy(direction) && state.trendM15<0)
            ? 100.0 : 0.0
         );

      double pressure=DirectionalPressure(state,direction);
      double opposition=OpposingPressure(state,direction);

      double pressureBalance=
         ClampValue(
            50.0+(pressure-opposition)*0.5,
            0.0,
            100.0
         );

      double health=
         momentumScore*0.20+
         primaryTrend*0.15+
         m5Trend*0.10+
         m15Trend*0.10+
         pressureBalance*0.15+
         state.movementWeight*0.10+
         state.marketScore*0.10+
         state.dataQualityScore*0.10;

      health-=state.reversalRisk*0.10;

      if(state.phase==GOLD_PHASE_EXHAUSTION)
         health-=10.0;

      if(state.phase==GOLD_PHASE_UNSTABLE)
         health-=15.0;

      if(state.phase==GOLD_PHASE_ACCELERATION &&
         momentum>0.0)
         health+=5.0;

      return ClampValue(health,0.0,100.0);
   }

   bool StrongMomentumSupports(
      SMarketState &state,
      ENUM_POSITION_TYPE direction
   )
   {
      if(!state.dataValid)
         return false;

      double momentum=DirectionalMomentum(state,direction);

      if(momentum<0.60)
         return false;

      bool primaryAligned=
         IsBuy(direction)
         ? state.trend>=0
         : state.trend<=0;

      if(!primaryAligned)
         return false;

      bool higherTimeframeAligned=
         (
            IsBuy(direction) &&
            (state.trendM5>0 || state.trendM15>0)
         )
         ||
         (
            !IsBuy(direction) &&
            (state.trendM5<0 || state.trendM15<0)
         );

      return higherTimeframeAligned &&
             state.movementWeight>=35.0 &&
             state.dataQualityScore>=50.0;
   }

   bool StrongOppositeThesis(
      SMarketState &state,
      ENUM_POSITION_TYPE direction
   )
   {
      if(!state.dataValid)
         return false;

      double momentum=DirectionalMomentum(state,direction);

      if(momentum>-0.80)
         return false;

      bool primaryOpposite=
         IsBuy(direction)
         ? state.trend<0
         : state.trend>0;

      bool higherTimeframeOpposite=
         (
            IsBuy(direction) &&
            (state.trendM5<0 || state.trendM15<0)
         )
         ||
         (
            !IsBuy(direction) &&
            (state.trendM5>0 || state.trendM15>0)
         );

      return primaryOpposite &&
             higherTimeframeOpposite &&
             state.reversalRisk>=55.0 &&
             state.dataQualityScore>=50.0;
   }

   // ---------------------------------------------------------------
   // CLOSED-CANDLE OPPOSING-EVIDENCE HYSTERESIS
   // ---------------------------------------------------------------

   int UpdateOpposingEvidence(
      SMarketState &state,
      SManagedPositionSnapshot &snapshot,
      long accountId
   )
   {
      if(!state.dataValid)
         return (int)LoadNumber(
            accountId,
            snapshot.identifier,
            "OPP",
            0.0
         );

      datetime closedBar=iTime(
         snapshot.symbol,
         PERIOD_M1,
         1
      );

      if(closedBar<=0)
         return (int)LoadNumber(
            accountId,
            snapshot.identifier,
            "OPP",
            0.0
         );

      datetime previousBar=(datetime)LoadNumber(
         accountId,
         snapshot.identifier,
         "LASTBAR",
         0.0
      );

      // Do not count the same completed candle on every timer call.
      if(closedBar<=previousBar)
      {
         return (int)LoadNumber(
            accountId,
            snapshot.identifier,
            "OPP",
            0.0
         );
      }

      SaveNumber(
         accountId,
         snapshot.identifier,
         "LASTBAR",
         (double)closedBar
      );

      int count=(int)LoadNumber(
         accountId,
         snapshot.identifier,
         "OPP",
         0.0
      );

      if(StrongOppositeThesis(state,snapshot.direction))
      {
         count++;
      }
      else
      {
         // Gradual decay prevents one neutral candle from erasing
         // all evidence, while allowing recovery to reduce the count.
         count=MathMax(0,count-1);
      }

      count=(int)ClampValue(count,0.0,10.0);

      SaveNumber(
         accountId,
         snapshot.identifier,
         "OPP",
         (double)count
      );

      return count;
   }

   // ---------------------------------------------------------------
   // PEAK-PROFIT PROTECTION
   // ---------------------------------------------------------------

   bool ProtectPeakProfit(
      CTrade &trade,
      SManagedPositionSnapshot &snapshot,
      SOriginalEntryContext &context,
      double initialRisk,
      double peakPrice,
      double currentR,
      double peakR,
      SMarketState &state
   )
   {
      if(initialRisk<=0.0 || peakR<0.75)
         return false;

      double giveback=peakR-currentR;

      bool momentumDeteriorating=
         state.dataValid &&
         (
            state.momentumWeakening ||
            state.reversalRisk>=65.0 ||
            state.phase==GOLD_PHASE_EXHAUSTION ||
            state.phase==GOLD_PHASE_UNSTABLE
         );

      if(giveback<0.20 && !momentumDeteriorating)
         return false;

      double lockDistance=
         MathMax(
            initialRisk*0.10,
            FavorableDistance(snapshot,context,peakPrice)*0.60
         );

      double candidate=
         IsBuy(snapshot.direction)
         ? context.entryPrice+lockDistance
         : context.entryPrice-lockDistance;

      return ImproveStop(
         trade,
         snapshot,
         candidate
      );
   }

   // ---------------------------------------------------------------
   // PARTIAL PROFIT MANAGEMENT
   // ---------------------------------------------------------------

   double PartialVolume(
      string symbol,
      double currentVolume
   )
   {
      double minimum=SymbolInfoDouble(
         symbol,
         SYMBOL_VOLUME_MIN
      );

      double step=SymbolInfoDouble(
         symbol,
         SYMBOL_VOLUME_STEP
      );

      if(
         minimum<=0.0 ||
         step<=0.0 ||
         currentVolume<=minimum
      )
         return 0.0;

      double requested=currentVolume*0.50;

      double closeVolume=
         MathFloor(requested/step)*step;

      closeVolume=NormalizeDouble(
         closeVolume,
         VolumePrecision(symbol)
      );

      double remaining=currentVolume-closeVolume;

      if(
         closeVolume<minimum ||
         remaining<minimum
      )
         return 0.0;

      return closeVolume;
   }

   bool TryPartialProfit(
      CTrade &trade,
      SManagedPositionSnapshot &snapshot,
      long accountId,
      double currentR,
      SMarketState &state
   )
   {
      if(!IsHedgingAccount())
         return false;

      if(currentR<1.0)
         return false;

      if(LoadFlag(
         accountId,
         snapshot.identifier,
         "PART"
      ))
         return false;

      if(!state.dataValid)
         return false;

      if(!StrongMomentumSupports(state,snapshot.direction))
         return false;

      if(state.spreadScore<35.0)
         return false;

      double closeVolume=PartialVolume(
         snapshot.symbol,
         snapshot.currentVolume
      );

      if(closeVolume<=0.0)
         return false;

      bool requestOK=trade.PositionClosePartial(
         snapshot.ticket,
         closeVolume
      );

      uint retcode=trade.ResultRetcode();

      if(
         !requestOK ||
         (
            retcode!=TRADE_RETCODE_DONE &&
            retcode!=TRADE_RETCODE_DONE_PARTIAL
         )
      )
      {
         Print(
            "PositionManager: partial close rejected. Ticket=",
            snapshot.ticket,
            " Retcode=",retcode,
            " ",trade.ResultRetcodeDescription()
         );

         return false;
      }

      // Verify the actual broker volume after the close.
      if(!PositionSelectByTicket(snapshot.ticket))
      {
         Print(
            "PositionManager: position disappeared after partial close. Ticket=",
            snapshot.ticket
         );

         return false;
      }

      double remaining=PositionGetDouble(POSITION_VOLUME);

      double tolerance=
         SymbolInfoDouble(
            snapshot.symbol,
            SYMBOL_VOLUME_STEP
         )*0.5;

      if(
         remaining<=0.0 ||
         remaining>=snapshot.currentVolume-tolerance
      )
      {
         Print(
            "PositionManager: partial close volume not confirmed. Ticket=",
            snapshot.ticket
         );

         return false;
      }

      SaveFlag(
         accountId,
         snapshot.identifier,
         "PART",
         true
      );

      snapshot.currentVolume=remaining;

      Print(
         "PositionManager: partial profit confirmed. Ticket=",
         snapshot.ticket,
         " Closed=",DoubleToString(
            closeVolume,
            VolumePrecision(snapshot.symbol)
         ),
         " Remaining=",DoubleToString(
            remaining,
            VolumePrecision(snapshot.symbol)
         )
      );

      return true;
   }

   // ---------------------------------------------------------------
   // CONTINUATION / RUNNER MANAGEMENT
   // ---------------------------------------------------------------

   bool TryExtendTakeProfit(
      CTrade &trade,
      SManagedPositionSnapshot &snapshot,
      SOriginalEntryContext &context,
      long accountId,
      double initialRisk,
      double currentR,
      SMarketState &state
   )
   {
      if(initialRisk<=0.0 || currentR<1.0)
         return false;

      if(snapshot.takeProfit<=0.0)
         return false;

      if(LoadFlag(
         accountId,
         snapshot.identifier,
         "EXT"
      ))
         return false;

      if(!state.dataValid)
         return false;

      if(!StrongMomentumSupports(state,snapshot.direction))
         return false;

      if(
         state.phase!=GOLD_PHASE_TRENDING &&
         state.phase!=GOLD_PHASE_ACCELERATION
      )
         return false;

      if(state.reversalRisk>=55.0 || state.spreadScore<40.0)
         return false;

      int digits=(int)SymbolInfoInteger(
         snapshot.symbol,
         SYMBOL_DIGITS
      );

      double newTP=
         IsBuy(snapshot.direction)
         ? snapshot.takeProfit+initialRisk*0.50
         : snapshot.takeProfit-initialRisk*0.50;

      newTP=NormalizeDouble(newTP,digits);

      MqlTick tick;

      if(!SymbolInfoTick(snapshot.symbol,tick))
         return false;

      double minimumDistance=MinimumStopDistance(snapshot.symbol);

      if(IsBuy(snapshot.direction))
      {
         if(newTP<=tick.ask+minimumDistance)
            return false;
      }
      else
      {
         if(newTP>=tick.bid-minimumDistance)
            return false;
      }

      bool requestOK=trade.PositionModify(
         snapshot.ticket,
         snapshot.stopLoss,
         newTP
      );

      uint retcode=trade.ResultRetcode();

      if(
         !requestOK ||
         (
            retcode!=TRADE_RETCODE_DONE &&
            retcode!=TRADE_RETCODE_NO_CHANGES
         )
      )
      {
         Print(
            "PositionManager: TP extension rejected. Ticket=",
            snapshot.ticket,
            " Retcode=",retcode
         );

         return false;
      }

      if(!ConfirmPositionModification(
         snapshot.ticket,
         snapshot.stopLoss,
         newTP,
         snapshot.symbol
      ))
      {
         Print(
            "PositionManager: TP extension not broker-confirmed. Ticket=",
            snapshot.ticket
         );

         return false;
      }

      SaveFlag(
         accountId,
         snapshot.identifier,
         "EXT",
         true
      );

      snapshot.takeProfit=newTP;

      Print(
         "PositionManager: continuation TP extension confirmed. Ticket=",
         snapshot.ticket,
         " New TP=",DoubleToString(newTP,digits)
      );

      return true;
   }

   // ---------------------------------------------------------------
   // ADAPTIVE ATR TRAILING
   // ---------------------------------------------------------------

   void ApplyAdaptiveTrailing(
      CTrade &trade,
      SManagedPositionSnapshot &snapshot,
      SOriginalEntryContext &context,
      double initialRisk,
      double currentR,
      SMarketState &state
   )
   {
      if(initialRisk<=0.0 || currentR<0.50)
         return;

      if(!state.dataValid || state.atr<=0.0)
         return;

      double distance=trailing.AdaptiveDistance(
         snapshot.symbol,
         state.atr,
         state.volatilityRatio
      );

      if(distance<=0.0)
         return;

      // Allow more room during healthy acceleration.
      // Tighten when the market becomes exhausted or unstable.
      if(state.phase==GOLD_PHASE_ACCELERATION)
         distance*=1.20;

      if(state.phase==GOLD_PHASE_EXHAUSTION)
         distance*=0.75;

      if(state.phase==GOLD_PHASE_UNSTABLE)
         distance*=0.60;

      if(state.reversalRisk>=70.0)
         distance*=0.75;

      double point=SymbolInfoDouble(
         snapshot.symbol,
         SYMBOL_POINT
      );

      int digits=(int)SymbolInfoInteger(
         snapshot.symbol,
         SYMBOL_DIGITS
      );

      if(point<=0.0)
         return;

      double candidate=trailing.ImprovedStop(
         snapshot.direction,
         snapshot.currentPrice,
         snapshot.stopLoss,
         distance,
         point,
         digits
      );

      // Do not allow this trailing stage to put the stop behind
      // the original entry once the position has earned +0.5R.
      if(IsBuy(snapshot.direction))
      {
         double minimumLock=
            context.entryPrice+initialRisk*0.05;

         candidate=MathMax(candidate,minimumLock);
      }
      else
      {
         double maximumLock=
            context.entryPrice-initialRisk*0.05;

         if(candidate<=0.0)
            candidate=maximumLock;
         else
            candidate=MathMin(candidate,maximumLock);
      }

      ImproveStop(
         trade,
         snapshot,
         candidate
      );
   }

   // ---------------------------------------------------------------
   // INVALIDATION / GRADUATED EXIT
   // ---------------------------------------------------------------

   bool ClosePositionConfirmed(
      CTrade &trade,
      SManagedPositionSnapshot &snapshot
   )
   {
      double oldVolume=snapshot.currentVolume;

      bool requestOK=trade.PositionClose(snapshot.ticket);

      uint retcode=trade.ResultRetcode();

      if(
         !requestOK ||
         (
            retcode!=TRADE_RETCODE_DONE &&
            retcode!=TRADE_RETCODE_DONE_PARTIAL
         )
      )
      {
         Print(
            "PositionManager: invalidation close rejected. Ticket=",
            snapshot.ticket,
            " Retcode=",retcode,
            " ",trade.ResultRetcodeDescription()
         );

         return false;
      }

      if(!PositionSelectByTicket(snapshot.ticket))
      {
         Print(
            "PositionManager: position closure confirmed. Ticket=",
            snapshot.ticket
         );

         return true;
      }

      double remaining=PositionGetDouble(POSITION_VOLUME);

      if(remaining<oldVolume)
      {
         Print(
            "PositionManager: close reduced position volume but did not ",
            "fully close it. Ticket=",snapshot.ticket,
            " Remaining=",DoubleToString(remaining,2)
         );

         return false;
      }

      Print(
         "PositionManager: broker did not confirm position closure. Ticket=",
         snapshot.ticket
      );

      return false;
   }

   bool CloseInvalidatedPosition(
      CTrade &trade,
      SManagedPositionSnapshot &snapshot,
      SOriginalEntryContext &context,
      double currentR,
      double peakR,
      int opposingCandles,
      SMarketState &state
   )
   {
      if(!state.dataValid)
         return false;

      if(opposingCandles<3)
         return false;

      if(!StrongOppositeThesis(state,snapshot.direction))
         return false;

      // A losing position can be exited after persistent, strong
      // invalidation. One opposing tick or one candle is insufficient.
      if(currentR<0.0)
      {
         Print(
            "PositionManager: persistent thesis invalidation. ",
            "Closing losing position. Ticket=",snapshot.ticket,
            " R=",DoubleToString(currentR,2),
            " Opposing candles=",opposingCandles
         );

         return ClosePositionConfirmed(trade,snapshot);
      }

      // For winners, require substantially stronger evidence:
      // a meaningful peak-profit giveback, exhausted/unstable market,
      // and at least three completed candles of opposing evidence.
      bool severeMarket=
         state.reversalRisk>=75.0 &&
         (
            state.phase==GOLD_PHASE_EXHAUSTION ||
            state.phase==GOLD_PHASE_UNSTABLE
         );

      bool meaningfulGiveback=
         peakR>=0.75 &&
         (peakR-currentR)>=0.50;

      if(severeMarket && meaningfulGiveback && currentR>0.0)
      {
         Print(
            "PositionManager: severe persistent reversal in winner. ",
            "Protecting remaining profit by closing. Ticket=",
            snapshot.ticket,
            " Current R=",DoubleToString(currentR,2),
            " Peak R=",DoubleToString(peakR,2)
         );

         return ClosePositionConfirmed(trade,snapshot);
      }

      // Otherwise, keep the position alive and let protective
      // stop management handle the deterioration.
      return false;
   }

   // ---------------------------------------------------------------
   // CONSERVATIVE MANAGEMENT WHEN ENTRY CONTEXT IS MISSING
   // ---------------------------------------------------------------

   void ManageWithoutOriginalContext(
      CTrade &trade,
      SManagedPositionSnapshot &snapshot,
      SMarketState &state
   )
   {
      // No original SL means no trustworthy initial R.
      // Do not fabricate R, partial-close thresholds, or TP extensions.
      if(
         !state.dataValid ||
         state.atr<=0.0 ||
         snapshot.openPrice<=0.0 ||
         snapshot.currentPrice<=0.0
      )
         return;

      double favorableMove=
         IsBuy(snapshot.direction)
         ? snapshot.currentPrice-snapshot.openPrice
         : snapshot.openPrice-snapshot.currentPrice;

      // Only begin fallback protection after price has moved at least
      // 0.75 ATR in favor. This is ATR-based, not an invented R value.
      if(favorableMove<state.atr*0.75)
         return;

      double point=SymbolInfoDouble(
         snapshot.symbol,
         SYMBOL_POINT
      );

      int digits=(int)SymbolInfoInteger(
         snapshot.symbol,
         SYMBOL_DIGITS
      );

      if(point<=0.0)
         return;

      double distance=trailing.AdaptiveDistance(
         snapshot.symbol,
         state.atr,
         state.volatilityRatio
      );

      if(distance<=0.0)
         return;

      if(state.phase==GOLD_PHASE_EXHAUSTION)
         distance*=0.75;

      if(state.phase==GOLD_PHASE_UNSTABLE)
         distance*=0.60;

      double candidate=trailing.ImprovedStop(
         snapshot.direction,
         snapshot.currentPrice,
         snapshot.stopLoss,
         distance,
         point,
         digits
      );

      // Once fallback management has a meaningful favorable move,
      // lock a small ATR-based amount without claiming it is 0.1R.
      double lockDistance=state.atr*0.10;

      if(IsBuy(snapshot.direction))
      {
         candidate=MathMax(
            candidate,
            snapshot.openPrice+lockDistance
         );
      }
      else
      {
         double lockPrice=snapshot.openPrice-lockDistance;

         if(candidate<=0.0)
            candidate=lockPrice;
         else
            candidate=MathMin(candidate,lockPrice);
      }

      ImproveStop(
         trade,
         snapshot,
         candidate
      );
   }

   // ---------------------------------------------------------------
   // SINGLE-POSITION SUPERVISOR
   // ---------------------------------------------------------------

   void ManageOne(
      CTrade &trade,
      ulong ticket,
      string symbol,
      long magic,
      long accountId,
      SMarketState &state
   )
   {
      SManagedPositionSnapshot snapshot;

      ZeroMemory(snapshot);

      if(!tracker.ReadSnapshot(
         ticket,
         symbol,
         magic,
         snapshot
      ))
         return;

      if(!snapshot.valid)
         return;

      if(snapshot.ticket==0 || snapshot.identifier==0)
         return;

      if(snapshot.currentVolume<=0.0)
         return;

      if(snapshot.openPrice<=0.0 || snapshot.currentPrice<=0.0)
         return;

      SOriginalEntryContext context;

      ZeroMemory(context);

      bool contextAvailable=LoadVerifiedContext(
         accountId,
         snapshot,
         context
      );

      // Missing or unrecoverable context does not disable all
      // protection. It only disables actions requiring original R.
      if(!contextAvailable)
      {
         Print(
            "PositionManager: original entry context unavailable. ",
            "Using conservative ATR fallback. Position ID=",
            snapshot.identifier
         );

         ManageWithoutOriginalContext(
            trade,
            snapshot,
            state
         );

         return;
      }

      double initialRisk=InitialRisk(context);

      if(initialRisk<=0.0)
      {
         Print(
            "PositionManager: original risk is unavailable. ",
            "Using conservative ATR fallback. Position ID=",
            snapshot.identifier
         );

         ManageWithoutOriginalContext(
            trade,
            snapshot,
            state
         );

         return;
      }

      double peakPrice=UpdatePeakPrice(
         snapshot,
         accountId
      );

      double currentR=CurrentProfitR(
         snapshot,
         context,
         initialRisk
      );

      double peakR=PeakProfitR(
         snapshot,
         context,
         initialRisk,
         peakPrice
      );

      // Persistent opposing evidence is updated only once per
      // newly completed M1 candle.
      int opposingCandles=UpdateOpposingEvidence(
         state,
         snapshot,
         accountId
      );

      double health=PositionHealthScore(
         state,
         snapshot.direction
      );

      Print(
         "PositionManager: ticket=",snapshot.ticket,
         " ID=",snapshot.identifier,
         " R=",DoubleToString(currentR,2),
         " PeakR=",DoubleToString(peakR,2),
         " Health=",DoubleToString(health,1),
         " Market=",market.GradeLabel(state.marketGrade),
         " Phase=",(int)state.phase,
         " OpposingBars=",opposingCandles
      );

      // First protect already-earned profit.
      ProtectPeakProfit(
         trade,
         snapshot,
         context,
         initialRisk,
         peakPrice,
         currentR,
         peakR,
         state
      );

      // A persistent thesis failure may close a losing position.
      // A winning position requires much stronger reversal evidence.
      if(CloseInvalidatedPosition(
         trade,
         snapshot,
         context,
         currentR,
         peakR,
         opposingCandles,
         state
      ))
         return;

      // Partial profits and runner extension are independent actions.
      TryPartialProfit(
         trade,
         snapshot,
         accountId,
         currentR,
         state
      );

      TryExtendTakeProfit(
         trade,
         snapshot,
         context,
         accountId,
         initialRisk,
         currentR,
         state
      );

      // ATR trailing starts after +0.5R. It never loosens an SL.
      ApplyAdaptiveTrailing(
         trade,
         snapshot,
         context,
         initialRisk,
         currentR,
         state
      );
   }

   // ---------------------------------------------------------------
   // ALL-POSITION SUPERVISOR
   // ---------------------------------------------------------------

   void ManageAll(
      CTrade &trade,
      string symbol,
      long magic,
      long accountId
   )
   {
      if(
         symbol=="" ||
         magic<=0 ||
         accountId<=0
      )
         return;

      SMarketState state;

      ZeroMemory(state);

      bool marketAvailable=market.Analyze(
         symbol,
         PERIOD_M1,
         state
      );

      if(!marketAvailable)
      {
         Print(
            "PositionManager: market analysis unavailable. ",
            "R-based context protection remains active; ",
            "market-dependent actions are skipped."
         );
      }

      int total=tracker.Count(symbol,magic);

      if(total<=0)
         return;

      // Snapshot ticket list before management. Partial closes or
      // broker-side changes can otherwise alter position indexing.
      ulong tickets[];

      ArrayResize(tickets,total);

      int collected=0;

      for(int i=0;i<total;i++)
      {
         ulong ticket=tracker.TicketAt(
            symbol,
            magic,
            i
         );

         if(ticket==0)
            continue;

         tickets[collected]=ticket;
         collected++;
      }

      ArrayResize(tickets,collected);

      for(int i=0;i<collected;i++)
      {
         ManageOne(
            trade,
            tickets[i],
            symbol,
            magic,
            accountId,
            state
         );
      }
   }

public:

   // ---------------------------------------------------------------
   // PRIMARY EA INTERFACE
   // Preserved exactly for GoldScalperEA.mq5.
   // ---------------------------------------------------------------

   void Manage(
      CTrade &trade,
      string symbol,
      long magic,
      long accountId,
      CSignalEngine &signalEngine
   )
   {
      // signalEngine is intentionally not used to change entries.
      // The post-entry supervisor relies on saved entry context and
      // completed-candle market evidence.
      ManageAll(
         trade,
         symbol,
         magic,
         accountId
      );
   }

   // ---------------------------------------------------------------
   // LEGACY COMPATIBILITY OVERLOAD
   // ---------------------------------------------------------------

   void Manage(
      CTrade &trade,
      string symbol,
      long magic,
      CSignalEngine &signalEngine
   )
   {
      long accountId=
         (long)AccountInfoInteger(ACCOUNT_LOGIN);

      ManageAll(
         trade,
         symbol,
         magic,
         accountId
      );
   }
};

#endif
