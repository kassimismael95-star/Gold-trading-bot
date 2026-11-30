
#ifndef GOLD_POSITION_MANAGER
#define GOLD_POSITION_MANAGER

#include <Trade/Trade.mqh>

#include "SignalEngine.mqh"
#include "PositionTracker.mqh"
#include "TrailingStopManager.mqh"
#include "MarketAnalyzer.mqh"
#include "TradeRecovery.mqh"

class CPositionManager
{
private:
   CPositionTracker tracker;
   CTrailingStopManager trailing;
   CMarketAnalyzer market;
   CTradeRecovery recovery;

   // =========================================================
   // PERSISTENT ACCOUNT / POSITION STATE
   // =========================================================

   string StateKey(
      string name,
      long accountId,
      ulong identifier
   )
   {
      return "GPM_" +
             (string)accountId + "_" +
             (string)identifier + "_" +
             name;
   }

   bool StateDone(
      string name,
      long accountId,
      ulong identifier
   )
   {
      string key=StateKey(name,accountId,identifier);

      return (
         GlobalVariableCheck(key) &&
         GlobalVariableGet(key)>0.5
      );
   }

   bool SaveState(
      string name,
      long accountId,
      ulong identifier
   )
   {
      string key=StateKey(name,accountId,identifier);

      if(GlobalVariableSet(key,1.0)==0)
         return false;

      GlobalVariableFlush();
      return true;
   }

   bool LoadNumber(
      string name,
      long accountId,
      ulong identifier,
      double &value
   )
   {
      string key=StateKey(name,accountId,identifier);

      if(!GlobalVariableCheck(key))
         return false;

      value=GlobalVariableGet(key);

      return MathIsValidNumber(value);
   }

   bool SaveNumber(
      string name,
      long accountId,
      ulong identifier,
      double value
   )
   {
      if(!MathIsValidNumber(value))
         return false;

      string key=StateKey(name,accountId,identifier);

      if(GlobalVariableSet(key,value)==0)
         return false;

      GlobalVariableFlush();
      return true;
   }

   bool NewClosedBar(
      string name,
      string symbol,
      long accountId,
      ulong identifier
   )
   {
      datetime closedBar=iTime(symbol,PERIOD_M1,1);

      if(closedBar<=0)
         return false;

      string key=StateKey(name,accountId,identifier);

      if(
         GlobalVariableCheck(key) &&
         GlobalVariableGet(key)==(double)closedBar
      )
         return false;

      if(GlobalVariableSet(key,(double)closedBar)==0)
         return false;

      GlobalVariableFlush();
      return true;
   }

   int LoadCounter(
      string name,
      long accountId,
      ulong identifier
   )
   {
      double value=0.0;

      if(!LoadNumber(name,accountId,identifier,value))
         return 0;

      return (int)MathMax(0.0,value);
   }

   void SaveCounter(
      string name,
      long accountId,
      ulong identifier,
      int value
   )
   {
      SaveNumber(
         name,
         accountId,
         identifier,
         (double)MathMax(0,value)
      );
   }

   // =========================================================
   // BASIC HELPERS
   // =========================================================

   bool IsBuy(ENUM_POSITION_TYPE direction)
   {
      return direction==POSITION_TYPE_BUY;
   }

   bool ContextMatchesPosition(
      SOriginalEntryContext &context,
      ENUM_POSITION_TYPE direction
   )
   {
      if(!context.valid)
         return false;

      if(direction==POSITION_TYPE_BUY)
         return context.side==ORDER_TYPE_BUY;

      if(direction==POSITION_TYPE_SELL)
         return context.side==ORDER_TYPE_SELL;

      return false;
   }

   int VolumePrecision(double step)
   {
      if(!MathIsValidNumber(step) || step<=0.0)
         return 2;

      int digits=0;

      while(
         digits<8 &&
         MathAbs(step-NormalizeDouble(step,digits))
            >0.00000001
      )
         digits++;

      return digits;
   }

   double ClampValue(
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

   double MinimumStopDistance(string symbol)
   {
      double point=SymbolInfoDouble(
         symbol,
         SYMBOL_POINT
      );

      if(point<=0.0)
         return 0.0;

      long stops=SymbolInfoInteger(
         symbol,
         SYMBOL_TRADE_STOPS_LEVEL
      );

      long freeze=SymbolInfoInteger(
         symbol,
         SYMBOL_TRADE_FREEZE_LEVEL
      );

      return (
         (double)MathMax(stops,freeze)+2.0
      )*point;
   }

   // =========================================================
   // POSITION IDENTITY
   // =========================================================

   bool IsExpectedPosition(
      ulong ticket,
      ulong expectedIdentifier,
      string expectedSymbol
   )
   {
      if(ticket==0 || expectedIdentifier==0)
         return false;

      if(!PositionSelectByTicket(ticket))
         return false;

      ulong actualIdentifier=(ulong)PositionGetInteger(
         POSITION_IDENTIFIER
      );

      string actualSymbol=PositionGetString(
         POSITION_SYMBOL
      );

      return (
         actualIdentifier==expectedIdentifier &&
         actualSymbol==expectedSymbol
      );
   }

   // =========================================================
   // TICK-SIZE PRICE NORMALIZATION
   // =========================================================

   double NormalizePriceDownToTick(
      string symbol,
      double price
   )
   {
      if(price<=0.0 || !MathIsValidNumber(price))
         return 0.0;

      double tickSize=SymbolInfoDouble(
         symbol,
         SYMBOL_TRADE_TICK_SIZE
      );

      if(tickSize<=0.0)
         tickSize=SymbolInfoDouble(
            symbol,
            SYMBOL_POINT
         );

      int digits=(int)SymbolInfoInteger(
         symbol,
         SYMBOL_DIGITS
      );

      if(
         tickSize<=0.0 ||
         digits<0 ||
         digits>8
      )
         return 0.0;

      double units=MathFloor(
         price/tickSize+0.000000001
      );

      return NormalizeDouble(
         units*tickSize,
         digits
      );
   }

   double NormalizePriceUpToTick(
      string symbol,
      double price
   )
   {
      if(price<=0.0 || !MathIsValidNumber(price))
         return 0.0;

      double tickSize=SymbolInfoDouble(
         symbol,
         SYMBOL_TRADE_TICK_SIZE
      );

      if(tickSize<=0.0)
         tickSize=SymbolInfoDouble(
            symbol,
            SYMBOL_POINT
         );

      int digits=(int)SymbolInfoInteger(
         symbol,
         SYMBOL_DIGITS
      );

      if(
         tickSize<=0.0 ||
         digits<0 ||
         digits>8
      )
         return 0.0;

      double units=MathCeil(
         price/tickSize-0.000000001
      );

      return NormalizeDouble(
         units*tickSize,
         digits
      );
   }

   double NormalizeStopPrice(
      string symbol,
      ENUM_POSITION_TYPE direction,
      double price
   )
   {
      // A BUY stop is below market; round down.
      // A SELL stop is above market; round up.
      if(direction==POSITION_TYPE_BUY)
         return NormalizePriceDownToTick(symbol,price);

      return NormalizePriceUpToTick(symbol,price);
   }

   double NormalizeTargetPrice(
      string symbol,
      ENUM_POSITION_TYPE direction,
      double price
   )
   {
      // A BUY target is above market; round up.
      // A SELL target is below market; round down.
      if(direction==POSITION_TYPE_BUY)
         return NormalizePriceUpToTick(symbol,price);

      return NormalizePriceDownToTick(symbol,price);
   }

   // =========================================================
   // BROKER STATE CONFIRMATION
   // =========================================================

   bool ConfirmPositionModification(
      ulong ticket,
      ulong expectedIdentifier,
      string expectedSymbol,
      ENUM_POSITION_TYPE direction,
      double requestedSL,
      double requestedTP,
      bool checkSL,
      bool checkTP
   )
   {
      if(!IsExpectedPosition(
         ticket,
         expectedIdentifier,
         expectedSymbol
      ))
         return false;

      double point=SymbolInfoDouble(
         expectedSymbol,
         SYMBOL_POINT
      );

      if(point<=0.0)
         point=0.0000001;

      double actualSL=PositionGetDouble(POSITION_SL);
      double actualTP=PositionGetDouble(POSITION_TP);

      if(checkSL)
      {
         if(requestedSL<=0.0 || actualSL<=0.0)
            return false;

         if(direction==POSITION_TYPE_BUY)
         {
            if(actualSL<requestedSL-point)
               return false;
         }
         else
         {
            if(actualSL>requestedSL+point)
               return false;
         }
      }

      if(checkTP)
      {
         if(requestedTP<=0.0 || actualTP<=0.0)
            return false;

         if(direction==POSITION_TYPE_BUY)
         {
            if(actualTP<requestedTP-point)
               return false;
         }
         else
         {
            if(actualTP>requestedTP+point)
               return false;
         }
      }

      return true;
   }

   // =========================================================
   // PROTECTIVE STOP MANAGEMENT
   // =========================================================

   bool ImproveStop(
      CTrade &trade,
      ulong ticket,
      ulong expectedIdentifier,
      string symbol,
      ENUM_POSITION_TYPE direction,
      double candidate,
      double currentSL,
      double currentTP
   )
   {
      double point=SymbolInfoDouble(
         symbol,
         SYMBOL_POINT
      );

      int digits=(int)SymbolInfoInteger(
         symbol,
         SYMBOL_DIGITS
      );

      if(
         !MathIsValidNumber(candidate) ||
         candidate<=0.0 ||
         point<=0.0 ||
         digits<0 ||
         digits>8
      )
         return false;

      // Refresh broker position immediately before modification.
      if(!IsExpectedPosition(
         ticket,
         expectedIdentifier,
         symbol
      ))
         return false;

      // Never use stale SL/TP arguments for the broker request.
      double actualSL=PositionGetDouble(POSITION_SL);
      double actualTP=PositionGetDouble(POSITION_TP);

      currentSL=actualSL;
      currentTP=actualTP;

      candidate=NormalizeStopPrice(
         symbol,
         direction,
         candidate
      );

      if(candidate<=0.0)
         return false;

      // Never loosen an existing protective stop.
      if(IsBuy(direction))
      {
         if(
            currentSL>0.0 &&
            candidate<=currentSL+point*0.5
         )
            return false;
      }
      else
      {
         if(
            currentSL>0.0 &&
            candidate>=currentSL-point*0.5
         )
            return false;
      }

      MqlTick tick;

      if(!SymbolInfoTick(symbol,tick))
         return false;

      double minimumDistance=MinimumStopDistance(symbol);

      if(IsBuy(direction))
      {
         if(
            candidate>=tick.bid ||
            tick.bid-candidate<minimumDistance
         )
            return false;
      }
      else
      {
         if(
            candidate<=tick.ask ||
            candidate-tick.ask<minimumDistance
         )
            return false;
      }

      // Check identity once more before sending the request.
      if(!IsExpectedPosition(
         ticket,
         expectedIdentifier,
         symbol
      ))
         return false;

      // Refresh the broker's current TP immediately before request.
      actualTP=PositionGetDouble(POSITION_TP);

      if(!trade.PositionModify(
         ticket,
         candidate,
         actualTP
      ))
      {
         Print(
            "Stop modification rejected. Ticket=",
            ticket,
            " Retcode=",
            trade.ResultRetcode(),
            " ",
            trade.ResultRetcodeDescription()
         );

         return false;
      }

      if(!ConfirmPositionModification(
         ticket,
         expectedIdentifier,
         symbol,
         direction,
         candidate,
         actualTP,
         true,
         false
      ))
      {
         Print(
            "Stop modification not broker-confirmed. Ticket=",
            ticket
         );

         return false;
      }

      Print(
         "Protective stop confirmed. Ticket=",
         ticket,
         " SL=",
         DoubleToString(candidate,digits)
      );

      return true;
   }

   // =========================================================
   // ORIGINAL ENTRY RISK
   // =========================================================

   double InitialRisk(
      SOriginalEntryContext &context
   )
   {
      if(
         !context.valid ||
         context.entryPrice<=0.0 ||
         context.initialStopLoss<=0.0
      )
         return 0.0;

      return MathAbs(
         context.entryPrice-context.initialStopLoss
      );
   }

   double FavorableDistance(
      ENUM_POSITION_TYPE direction,
      double entryPrice,
      double marketPrice
   )
   {
      if(direction==POSITION_TYPE_BUY)
         return marketPrice-entryPrice;

      if(direction==POSITION_TYPE_SELL)
         return entryPrice-marketPrice;

      return 0.0;
   }

   double CurrentProfitR(
      ENUM_POSITION_TYPE direction,
      double entryPrice,
      double currentPrice,
      double initialRisk
   )
   {
      if(initialRisk<=0.0)
         return 0.0;

      return FavorableDistance(
         direction,
         entryPrice,
         currentPrice
      )/initialRisk;
   }

   double PeakProfitR(
      ENUM_POSITION_TYPE direction,
      double entryPrice,
      double peakPrice,
      double initialRisk
   )
   {
      return CurrentProfitR(
         direction,
         entryPrice,
         peakPrice,
         initialRisk
      );
   }

   // =========================================================
   // PERSISTENT PEAK PRICE
   // =========================================================

   bool UpdatePeakPrice(
      long accountId,
      ulong identifier,
      ENUM_POSITION_TYPE direction,
      double currentPrice,
      double &peakPrice
   )
   {
      if(
         accountId<=0 ||
         identifier==0 ||
         currentPrice<=0.0 ||
         !MathIsValidNumber(currentPrice)
      )
         return false;

      double savedPeak=0.0;

      bool exists=LoadNumber(
         "PeakPrice",
         accountId,
         identifier,
         savedPeak
      );

      if(!exists || savedPeak<=0.0)
      {
         peakPrice=currentPrice;

         return SaveNumber(
            "PeakPrice",
            accountId,
            identifier,
            peakPrice
         );
      }

      peakPrice=savedPeak;

      bool improved=false;

      if(direction==POSITION_TYPE_BUY)
      {
         if(currentPrice>peakPrice)
         {
            peakPrice=currentPrice;
            improved=true;
         }
      }
      else if(direction==POSITION_TYPE_SELL)
      {
         if(currentPrice<peakPrice)
         {
            peakPrice=currentPrice;
            improved=true;
         }
      }

      if(improved)
      {
         return SaveNumber(
            "PeakPrice",
            accountId,
            identifier,
            peakPrice
         );
      }

      return true;
   }

   // =========================================================
   // MARKET EVIDENCE / POSITION HEALTH
   // =========================================================

   double DirectionalMomentum(
      SMarketState &state,
      ENUM_POSITION_TYPE direction
   )
   {
      double momentum=market.NormalizedMomentum(state);

      return IsBuy(direction) ? momentum : -momentum;
   }

   double PositionHealthScore(
      SMarketState &state,
      ENUM_POSITION_TYPE direction
   )
   {
      if(!state.dataValid || state.atr<=0.0)
         return 0.0;

      double score=50.0;

      double momentum=DirectionalMomentum(
         state,
         direction
      );

      score+=ClampValue(momentum,-1.0,1.0)*18.0;

      if(IsBuy(direction))
      {
         if(state.trendM5>0)
            score+=6.0;
         else if(state.trendM5<0)
            score-=6.0;

         if(state.trendM15>0)
            score+=7.0;
         else if(state.trendM15<0)
            score-=7.0;

         score+=(
            state.bullishPressure-
            state.bearishPressure
         )*0.10;
      }
      else
      {
         if(state.trendM5<0)
            score+=6.0;
         else if(state.trendM5>0)
            score-=6.0;

         if(state.trendM15<0)
            score+=7.0;
         else if(state.trendM15>0)
            score-=7.0;

         score+=(
            state.bearishPressure-
            state.bullishPressure
         )*0.10;
      }

      score+=(state.movementWeight-50.0)*0.12;
      score+=(state.structureScore-50.0)*0.10;
      score-=state.reversalRisk*0.18;

      double quality=ClampValue(
         state.dataQualityScore,
         0.0,
         100.0
      );

      score=50.0+(score-50.0)*(quality/100.0);

      if(state.spreadAtrRatio>0.15)
         score-=5.0;

      return ClampValue(score,0.0,100.0);
   }

   bool StrongContinuation(
      SMarketState &state,
      ENUM_POSITION_TYPE direction
   )
   {
      if(!state.dataValid || state.atr<=0.0)
         return false;

      double momentum=DirectionalMomentum(
         state,
         direction
      );

      if(momentum<0.60)
         return false;

      if(state.alignedTimeframes<2)
         return false;

      if(state.reversalRisk>55.0)
         return false;

      if(state.dataQualityScore<45.0)
         return false;

      if(
         state.phase==GOLD_PHASE_EXHAUSTION ||
         state.phase==GOLD_PHASE_UNSTABLE
      )
         return false;

      return true;
   }

   bool StrongOppositeEvidence(
      SMarketState &state,
      ENUM_POSITION_TYPE direction
   )
   {
      if(!state.dataValid || state.atr<=0.0)
         return false;

      double momentum=DirectionalMomentum(
         state,
         direction
      );

      if(momentum>-0.65)
         return false;

      bool oppositeTrend=false;

      if(IsBuy(direction))
      {
         oppositeTrend=
            state.trendM5<0 &&
            state.trendM15<0;
      }
      else
      {
         oppositeTrend=
            state.trendM5>0 &&
            state.trendM15>0;
      }

      bool pressureOpposite=false;

      if(IsBuy(direction))
      {
         pressureOpposite=
            state.bearishPressure>
            state.bullishPressure;
      }
      else
      {
         pressureOpposite=
            state.bullishPressure>
            state.bearishPressure;
      }

      return (
         oppositeTrend &&
         pressureOpposite &&
         state.reversalRisk>=45.0 &&
         state.dataQualityScore>=45.0
      );
   }

   // =========================================================
   // THESIS PERSISTENCE
   // =========================================================

   int UpdateOpposingEvidence(
      SMarketState &state,
      ENUM_POSITION_TYPE direction,
      string symbol,
      long accountId,
      ulong identifier
   )
   {
      if(!NewClosedBar(
         "ThesisBar",
         symbol,
         accountId,
         identifier
      ))
      {
         return LoadCounter(
            "OpposingBars",
            accountId,
            identifier
         );
      }

      int count=LoadCounter(
         "OpposingBars",
         accountId,
         identifier
      );

      if(StrongOppositeEvidence(state,direction))
         count++;
      else
         count=0;

      count=(int)MathMin(count,20);

      SaveCounter(
         "OpposingBars",
         accountId,
         identifier,
         count
      );

      return count;
   }

   // =========================================================
   // VOLUME HELPERS
   // =========================================================

   double PartialVolume(
      string symbol,
      double currentVolume
   )
   {
      double minimum=SymbolInfoDouble(
         symbol,
         SYMBOL_VOLUME_MIN
      );

      double maximum=SymbolInfoDouble(
         symbol,
         SYMBOL_VOLUME_MAX
      );

      double step=SymbolInfoDouble(
         symbol,
         SYMBOL_VOLUME_STEP
      );

      if(
         minimum<=0.0 ||
         step<=0.0 ||
         maximum<minimum ||
         currentVolume<=0.0 ||
         !MathIsValidNumber(currentVolume)
      )
         return 0.0;

      if(currentVolume<minimum*2.0)
         return 0.0;

      double requested=currentVolume*0.50;

      double volume=MathFloor(
         requested/step+0.00000001
      )*step;

      volume=NormalizeDouble(
         volume,
         VolumePrecision(step)
      );

      if(volume<minimum || volume>maximum)
         return 0.0;

      if(
         currentVolume-volume<
         minimum-0.00000001
      )
         return 0.0;

      return volume;
   }

   // =========================================================
   // PARTIAL PROFIT
   // =========================================================

   void TryPartialProfit(
      CTrade &trade,
      ulong ticket,
      string symbol,
      long accountId,
      ulong identifier,
      ENUM_POSITION_TYPE direction,
      SMarketState &state
   )
   {
      if(
         AccountInfoInteger(ACCOUNT_MARGIN_MODE)!=
         ACCOUNT_MARGIN_MODE_RETAIL_HEDGING
      )
         return;

      if(!state.dataValid)
         return;

      if(!StrongContinuation(state,direction))
         return;

      if(StateDone(
         "PartialDone",
         accountId,
         identifier
      ))
         return;

      if(!IsExpectedPosition(
         ticket,
         identifier,
         symbol
      ))
         return;

      double currentVolume=PositionGetDouble(
         POSITION_VOLUME
      );

      double closeVolume=PartialVolume(
         symbol,
         currentVolume
      );

      if(closeVolume<=0.0)
         return;

      double step=SymbolInfoDouble(
         symbol,
         SYMBOL_VOLUME_STEP
      );

      double minimum=SymbolInfoDouble(
         symbol,
         SYMBOL_VOLUME_MIN
      );

      if(step<=0.0 || minimum<=0.0)
         return;

      // Capture the exact position identity and volume before request.
      ulong beforeIdentifier=(ulong)PositionGetInteger(
         POSITION_IDENTIFIER
      );

      if(beforeIdentifier!=identifier)
         return;

      if(!trade.PositionClosePartial(
         ticket,
         closeVolume
      ))
      {
         Print(
            "Partial close rejected. Ticket=",
            ticket,
            " Retcode=",
            trade.ResultRetcode(),
            " ",
            trade.ResultRetcodeDescription()
         );

         return;
      }

      uint retcode=trade.ResultRetcode();

      if(
         retcode!=TRADE_RETCODE_DONE &&
         retcode!=TRADE_RETCODE_DONE_PARTIAL
      )
      {
         Print(
            "Partial close request did not receive a completed retcode. Ticket=",
            ticket,
            " Retcode=",
            retcode
         );

         return;
      }

      // A missing ticket is ambiguous; do not assume success.
      if(!PositionSelectByTicket(ticket))
      {
         Print(
            "Partial close result ambiguous: original ticket is no longer selectable. ",
            "Identifier=",
            identifier
         );

         return;
      }

      ulong afterIdentifier=(ulong)PositionGetInteger(
         POSITION_IDENTIFIER
      );

      string afterSymbol=PositionGetString(
         POSITION_SYMBOL
      );

      if(
         afterIdentifier!=identifier ||
         afterSymbol!=symbol
      )
      {
         Print(
            "Partial close verification failed: position identity changed. Ticket=",
            ticket
         );

         return;
      }

      double remaining=PositionGetDouble(
         POSITION_VOLUME
      );

      double actualClosed=currentVolume-remaining;

      double tolerance=MathMax(
         step*0.51,
         0.00000001
      );

      bool correctReduction=(
         actualClosed>0.0 &&
         MathAbs(actualClosed-closeVolume)<=tolerance
      );

      bool validRemaining=(
         remaining>=minimum-0.00000001
      );

      if(correctReduction && validRemaining)
      {
         if(!SaveState(
            "PartialDone",
            accountId,
            identifier
         ))
         {
            Print(
               "Partial close executed but completion state could not be saved. ",
               "Identifier=",
               identifier
            );
         }

         Print(
            "Partial close confirmed. Ticket=",
            ticket,
            " Closed volume=",
            DoubleToString(
               actualClosed,
               VolumePrecision(step)
            ),
            " Remaining=",
            DoubleToString(
               remaining,
               VolumePrecision(step)
            )
         );
      }
      else
      {
         Print(
            "Partial close volume verification failed. Ticket=",
            ticket,
            " Requested=",
            DoubleToString(closeVolume,VolumePrecision(step)),
            " Actual reduction=",
            DoubleToString(actualClosed,VolumePrecision(step)),
            " Remaining=",
            DoubleToString(remaining,VolumePrecision(step))
         );
      }
   }

   // =========================================================
   // TARGET EXTENSION
   // =========================================================

   void TryExtendTarget(
      CTrade &trade,
      ulong ticket,
      string symbol,
      long accountId,
      ulong identifier,
      ENUM_POSITION_TYPE direction,
      double initialRisk,
      SMarketState &state
   )
   {
      if(initialRisk<=0.0)
         return;

      if(!StrongContinuation(state,direction))
         return;

      if(StateDone(
         "TargetExtended",
         accountId,
         identifier
      ))
         return;

      if(!IsExpectedPosition(
         ticket,
         identifier,
         symbol
      ))
         return;

      double currentTP=PositionGetDouble(POSITION_TP);
      double currentSL=PositionGetDouble(POSITION_SL);

      if(currentTP<=0.0)
         return;

      double point=SymbolInfoDouble(
         symbol,
         SYMBOL_POINT
      );

      int digits=(int)SymbolInfoInteger(
         symbol,
         SYMBOL_DIGITS
      );

      if(point<=0.0 || digits<0 || digits>8)
         return;

      double extension=initialRisk*0.50;

      double candidate=IsBuy(direction)
         ? currentTP+extension
         : currentTP-extension;

      candidate=NormalizeTargetPrice(
         symbol,
         direction,
         candidate
      );

      if(candidate<=0.0)
         return;

      MqlTick tick;

      if(!SymbolInfoTick(symbol,tick))
         return;

      double minimumDistance=MinimumStopDistance(symbol);

      if(IsBuy(direction))
      {
         if(
            candidate<=currentTP+point*0.5 ||
            candidate-tick.ask<minimumDistance
         )
            return;
      }
      else
      {
         if(
            candidate>=currentTP-point*0.5 ||
            tick.bid-candidate<minimumDistance
         )
            return;
      }

      // Refresh identity and both broker values before modification.
      if(!IsExpectedPosition(
         ticket,
         identifier,
         symbol
      ))
         return;

      currentSL=PositionGetDouble(POSITION_SL);
      currentTP=PositionGetDouble(POSITION_TP);

      if(currentTP<=0.0)
         return;

      // Recheck extension direction against the latest TP.
      if(IsBuy(direction))
      {
         if(candidate<=currentTP+point*0.5)
            return;
      }
      else
      {
         if(candidate>=currentTP-point*0.5)
            return;
      }

      if(!trade.PositionModify(
         ticket,
         currentSL,
         candidate
      ))
      {
         Print(
            "TP extension rejected. Ticket=",
            ticket,
            " Retcode=",
            trade.ResultRetcode(),
            " ",
            trade.ResultRetcodeDescription()
         );

         return;
      }

      if(!ConfirmPositionModification(
         ticket,
         identifier,
         symbol,
         direction,
         currentSL,
         candidate,
         false,
         true
      ))
      {
         Print(
            "TP extension not broker-confirmed. Ticket=",
            ticket
         );

         return;
      }

      SaveState(
         "TargetExtended",
         accountId,
         identifier
      );

      Print(
         "Continuation target extension confirmed. Ticket=",
         ticket,
         " New TP=",
         DoubleToString(candidate,digits)
      );
   }

   // =========================================================
   // PROFIT PEAK PROTECTION
   // =========================================================

   void ProtectPeakProfit(
      CTrade &trade,
      ulong ticket,
      string symbol,
      long accountId,
      ulong identifier,
      ENUM_POSITION_TYPE direction,
      double entryPrice,
      double initialRisk,
      double currentPrice,
      double currentSL,
      double currentTP,
      SMarketState &state
   )
   {
      if(
         initialRisk<=0.0 ||
         entryPrice<=0.0 ||
         currentPrice<=0.0
      )
         return;

      double peakPrice=0.0;

      if(!UpdatePeakPrice(
         accountId,
         identifier,
         direction,
         currentPrice,
         peakPrice
      ))
         return;

      double peakR=PeakProfitR(
         direction,
         entryPrice,
         peakPrice,
         initialRisk
      );

      double currentR=CurrentProfitR(
         direction,
         entryPrice,
         currentPrice,
         initialRisk
      );

      double givebackR=peakR-currentR;

      if(peakR<0.75)
         return;

      bool retracementDetected=givebackR>=0.20;

      bool momentumWarning=
         state.dataValid &&
         (
            state.momentumWeakening ||
            PositionHealthScore(state,direction)<42.0 ||
            state.reversalRisk>=65.0
         );

      if(!retracementDetected && !momentumWarning)
         return;

      double favorableDistance=FavorableDistance(
         direction,
         entryPrice,
         peakPrice
      );

      if(favorableDistance<=0.0)
         return;

      double lockedDistance=MathMax(
         initialRisk*0.10,
         favorableDistance*0.60
      );

      double candidate=IsBuy(direction)
         ? entryPrice+lockedDistance
         : entryPrice-lockedDistance;

      ImproveStop(
         trade,
         ticket,
         identifier,
         symbol,
         direction,
         candidate,
         currentSL,
         currentTP
      );
   }

   // =========================================================
   // ATR-BASED FALLBACK WHEN ORIGINAL CONTEXT IS MISSING
   // =========================================================

   void ManageWithoutOriginalContext(
      CTrade &trade,
      SManagedPositionSnapshot &snapshot,
      string symbol,
      long accountId,
      SMarketState &state
   )
   {
      if(
         snapshot.openPrice<=0.0 ||
         snapshot.currentPrice<=0.0
      )
         return;

      double atr=state.atr;

      if(atr<=0.0)
         atr=market.ATR(symbol,PERIOD_M1,14);

      if(atr<=0.0)
         return;

      double favorable=FavorableDistance(
         snapshot.direction,
         snapshot.openPrice,
         snapshot.currentPrice
      );

      if(favorable<atr*0.75)
         return;

      if(!IsExpectedPosition(
         snapshot.ticket,
         snapshot.identifier,
         symbol
      ))
         return;

      double currentSL=PositionGetDouble(POSITION_SL);
      double currentTP=PositionGetDouble(POSITION_TP);

      double volatilityRatio=1.0;

      if(state.dataValid && state.volatilityRatio>0.0)
         volatilityRatio=state.volatilityRatio;

      double distance=trailing.AdaptiveDistance(
         symbol,
         atr,
         volatilityRatio
      );

      if(distance<=0.0)
         return;

      if(
         state.dataValid &&
         (
            state.momentumWeakening ||
            state.reversalRisk>=60.0 ||
            state.phase==GOLD_PHASE_EXHAUSTION ||
            state.phase==GOLD_PHASE_UNSTABLE
         )
      )
      {
         distance=MathMax(
            MinimumStopDistance(symbol),
            distance*0.75
         );
      }

      double point=SymbolInfoDouble(
         symbol,
         SYMBOL_POINT
      );

      int digits=(int)SymbolInfoInteger(
         symbol,
         SYMBOL_DIGITS
      );

      if(point<=0.0 || digits<0 || digits>8)
         return;

      double candidate=trailing.ImprovedStop(
         snapshot.direction,
         snapshot.currentPrice,
         currentSL,
         distance,
         point,
         digits
      );

      if(candidate<=0.0)
         return;

      ImproveStop(
         trade,
         snapshot.ticket,
         snapshot.identifier,
         symbol,
         snapshot.direction,
         candidate,
         currentSL,
         currentTP
      );

      Print(
         "Fallback position protection evaluated. Ticket=",
         snapshot.ticket,
         " Original entry context unavailable; no R-based action taken."
      );
   }

   // =========================================================
   // PERSISTENT THESIS INVALIDATION
   // =========================================================

   bool CloseInvalidatedPosition(
      CTrade &trade,
      ulong ticket,
      long accountId,
      ulong identifier,
      SManagedPositionSnapshot &snapshot,
      SMarketState &state,
      int opposingBars
   )
   {
      if(opposingBars<3)
         return false;

      if(!StrongOppositeEvidence(
         state,
         snapshot.direction
      ))
         return false;

      if(StateDone(
         "ThesisExit",
         accountId,
         identifier
      ))
         return false;

      if(!IsExpectedPosition(
         ticket,
         identifier,
         snapshot.symbol
      ))
         return false;

      if(snapshot.floatingProfit>=0.0)
      {
         Print(
            "Persistent thesis deterioration detected on profitable position. ",
            "Protective stop management takes priority. Ticket=",
            ticket
         );

         return false;
      }

      if(!trade.PositionClose(ticket))
      {
         Print(
            "Thesis exit rejected. Ticket=",
            ticket,
            " Retcode=",
            trade.ResultRetcode(),
            " ",
            trade.ResultRetcodeDescription()
         );

         return false;
      }

      uint retcode=trade.ResultRetcode();

      if(
         retcode!=TRADE_RETCODE_DONE &&
         retcode!=TRADE_RETCODE_DONE_PARTIAL
      )
      {
         Print(
            "Thesis exit did not receive a completed retcode. Ticket=",
            ticket,
            " Retcode=",
            retcode
         );

         return false;
      }

      // Do not rely only on the old ticket. Search for the same
      // position identifier in case the broker changed its ticket.
      ulong remainingTicket=tracker.FindTicketByIdentifier(
         identifier,
         snapshot.symbol,
         snapshot.magic
      );

      if(remainingTicket==0)
      {
         SaveState(
            "ThesisExit",
            accountId,
            identifier
         );

         Print(
            "Persistent thesis invalidation close confirmed. Ticket=",
            ticket,
            " Opposing closed candles=",
            opposingBars
         );

         return true;
      }

      Print(
         "Thesis exit not confirmed. Original position identifier remains open. ",
         "Identifier=",
         identifier,
         " Current ticket=",
         remainingTicket
      );

      return false;
   }

   // =========================================================
   // ADAPTIVE TRAILING DISTANCE
   // =========================================================

   double PositionTrailingDistance(
      string symbol,
      SMarketState &state,
      ENUM_POSITION_TYPE direction
   )
   {
      if(!state.dataValid || state.atr<=0.0)
         return 0.0;

      double distance=trailing.AdaptiveDistance(
         symbol,
         state.atr,
         state.volatilityRatio
      );

      if(distance<=0.0)
         return 0.0;

      double health=PositionHealthScore(
         state,
         direction
      );

      if(
         health>=72.0 &&
         state.phase==GOLD_PHASE_ACCELERATION
      )
      {
         distance*=1.15;
      }

      if(
         health<42.0 ||
         state.phase==GOLD_PHASE_EXHAUSTION ||
         state.phase==GOLD_PHASE_UNSTABLE
      )
      {
         distance*=0.70;
      }
      else if(state.momentumWeakening)
      {
         distance*=0.85;
      }

      return MathMax(
         MinimumStopDistance(symbol),
         distance
      );
   }

   // =========================================================
   // MANAGE ONE POSITION
   // =========================================================

   void ManageOne(
      CTrade &trade,
      string symbol,
      long magic,
      long accountId,
      ulong ticket,
      SMarketState &state
   )
   {
      SManagedPositionSnapshot snapshot;

      if(!tracker.ReadSnapshot(
         ticket,
         symbol,
         magic,
         snapshot
      ))
         return;

      if(!snapshot.valid || snapshot.identifier==0)
         return;

      SOriginalEntryContext context;

      bool hasContext=recovery.LoadEntryContext(
         accountId,
         snapshot.identifier,
         context
      );

      if(!hasContext)
      {
         hasContext=recovery.RecoverEntryContextFromHistory(
            accountId,
            snapshot.identifier,
            magic,
            symbol,
            context
         );

         if(hasContext)
         {
            Print(
               "Position entry context recovered. Ticket=",
               ticket,
               " Identifier=",
               snapshot.identifier,
               " History recovered=",
               context.historyRecovered,
               " Signal context available=",
               context.signalContextAvailable
            );
         }
      }

      if(
         hasContext &&
         !ContextMatchesPosition(
            context,
            snapshot.direction
         )
      )
      {
         hasContext=false;
         context.valid=false;

         Print(
            "Position context direction mismatch. ",
            "R-based management disabled. Identifier=",
            snapshot.identifier
         );
      }

      // ------------------------------------------------------
      // NO ORIGINAL CONTEXT
      // ------------------------------------------------------

      if(!hasContext)
      {
         ManageWithoutOriginalContext(
            trade,
            snapshot,
            symbol,
            accountId,
            state
         );

         return;
      }

      double initialRisk=InitialRisk(context);

      if(initialRisk<=0.0)
      {
         ManageWithoutOriginalContext(
            trade,
            snapshot,
            symbol,
            accountId,
            state
         );

         return;
      }

      double entryPrice=context.entryPrice;

      double rMultiple=CurrentProfitR(
         snapshot.direction,
         entryPrice,
         snapshot.currentPrice,
         initialRisk
      );

      // ------------------------------------------------------
      // UPDATE PEAK PRICE
      // ------------------------------------------------------

      double peakPrice=0.0;

      if(!UpdatePeakPrice(
         accountId,
         snapshot.identifier,
         snapshot.direction,
         snapshot.currentPrice,
         peakPrice
      ))
      {
         Print(
            "Could not persist peak price. Ticket=",
            ticket
         );
      }

      // ------------------------------------------------------
      // UPDATE OPPOSING EVIDENCE
      // ------------------------------------------------------

      int opposingBars=0;

      if(state.dataValid)
      {
         opposingBars=UpdateOpposingEvidence(
            state,
            snapshot.direction,
            symbol,
            accountId,
            snapshot.identifier
         );
      }

      // ------------------------------------------------------
      // POSITION HEALTH
      // ------------------------------------------------------

      double health=0.0;

      if(state.dataValid)
      {
         health=PositionHealthScore(
            state,
            snapshot.direction
         );

         Print(
            "Position intelligence. Ticket=",
            ticket,
            " Health=",
            DoubleToString(health,1),
            "/100",
            " R=",
            DoubleToString(rMultiple,2),
            " Opposing bars=",
            opposingBars,
            " Market phase=",
            (int)state.phase
         );
      }

      // ------------------------------------------------------
      // THESIS INVALIDATION
      // ------------------------------------------------------

      if(state.dataValid)
      {
         if(CloseInvalidatedPosition(
            trade,
            ticket,
            accountId,
            snapshot.identifier,
            snapshot,
            state,
            opposingBars
         ))
            return;
      }

      // ------------------------------------------------------
      // +1R STAGED PROFIT PROTECTION
      // ------------------------------------------------------

      if(rMultiple>=1.0)
      {
         double protectedPrice=IsBuy(snapshot.direction)
            ? entryPrice+initialRisk*0.10
            : entryPrice-initialRisk*0.10;

         ImproveStop(
            trade,
            ticket,
            snapshot.identifier,
            symbol,
            snapshot.direction,
            protectedPrice,
            snapshot.stopLoss,
            snapshot.takeProfit
         );

         if(!IsExpectedPosition(
            ticket,
            snapshot.identifier,
            symbol
         ))
            return;

         if(state.dataValid)
         {
            TryPartialProfit(
               trade,
               ticket,
               symbol,
               accountId,
               snapshot.identifier,
               snapshot.direction,
               state
            );

            TryExtendTarget(
               trade,
               ticket,
               symbol,
               accountId,
               snapshot.identifier,
               snapshot.direction,
               initialRisk,
               state
            );
         }
      }

      // ------------------------------------------------------
      // PEAK PROFIT RETRACEMENT PROTECTION
      // ------------------------------------------------------

      if(!IsExpectedPosition(
         ticket,
         snapshot.identifier,
         symbol
      ))
         return;

      double latestSL=PositionGetDouble(POSITION_SL);
      double latestTP=PositionGetDouble(POSITION_TP);

      ProtectPeakProfit(
         trade,
         ticket,
         symbol,
         accountId,
         snapshot.identifier,
         snapshot.direction,
         entryPrice,
         initialRisk,
         snapshot.currentPrice,
         latestSL,
         latestTP,
         state
      );

      // ------------------------------------------------------
      // ATR TRAILING
      // ------------------------------------------------------

      if(
         rMultiple<0.50 ||
         !state.dataValid ||
         state.atr<=0.0
      )
         return;

      if(!IsExpectedPosition(
         ticket,
         snapshot.identifier,
         symbol
      ))
         return;

      double currentSL=PositionGetDouble(POSITION_SL);
      double currentTP=PositionGetDouble(POSITION_TP);

      double point=SymbolInfoDouble(
         symbol,
         SYMBOL_POINT
      );

      int digits=(int)SymbolInfoInteger(
         symbol,
         SYMBOL_DIGITS
      );

      if(point<=0.0 || digits<0 || digits>8)
         return;

      double distance=PositionTrailingDistance(
         symbol,
         state,
         snapshot.direction
      );

      if(distance<=0.0)
         return;

      double candidate=trailing.ImprovedStop(
         snapshot.direction,
         snapshot.currentPrice,
         currentSL,
         distance,
         point,
         digits
      );

      if(candidate<=0.0)
         return;

      ImproveStop(
         trade,
         ticket,
         snapshot.identifier,
         symbol,
         snapshot.direction,
         candidate,
         currentSL,
         currentTP
      );
   }

   // =========================================================
   // MANAGE ALL POSITIONS INDEPENDENTLY
   // =========================================================

   void ManageAll(
      CTrade &trade,
      string symbol,
      long magic,
      long accountId
   )
   {
      if(
         symbol=="" ||
         accountId<=0
      )
         return;

      SMarketState state;

      bool analysisAvailable=market.Analyze(
         symbol,
         PERIOD_M1,
         state
      );

      if(!analysisAvailable)
      {
         state.dataValid=false;

         Print(
            "Market analysis unavailable for ",
            symbol,
            ". Context-based and fallback protection will continue "
            "where their required data is available."
         );
      }

      ulong tickets[];

      int total=PositionsTotal();

      ArrayResize(tickets,total);

      int used=0;

      // Snapshot tickets before management operations.
      for(int i=total-1;i>=0;i--)
      {
         ulong ticket=PositionGetTicket(i);

         if(ticket==0)
            continue;

         if(tracker.IsManagedPosition(
            ticket,
            symbol,
            magic
         ))
         {
            tickets[used]=ticket;
            used++;
         }
      }

      ArrayResize(tickets,used);

      for(int j=0;j<used;j++)
      {
         ManageOne(
            trade,
            symbol,
            magic,
            accountId,
            tickets[j],
            state
         );
      }
   }

public:

   // Existing interface used by GoldScalperEA.mq5.
   void Manage(
      CTrade &trade,
      string symbol,
      long magic,
      long accountId,
      CSignalEngine &signalEngine
   )
   {
      ManageAll(
         trade,
         symbol,
         magic,
         accountId
      );
   }

   // Compatibility interface for existing callers.
   void Manage(
      CTrade &trade,
      string symbol,
      long magic,
      CSignalEngine &signalEngine
   )
   {
      long login=AccountInfoInteger(ACCOUNT_LOGIN);

      ManageAll(
         trade,
         symbol,
         magic,
         login
      );
   }
};

#endif
