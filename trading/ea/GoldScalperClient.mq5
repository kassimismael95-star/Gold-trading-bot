
#property strict
#property version   "1.10"
#property description "Gold Scalper AI - Render Signal Receiver for Exness MT5"

#include <Trade/Trade.mqh>

CTrade trade;

// ============================================================
// ACCOUNT MODE
// ============================================================

enum ENUM_GSC_ACCOUNT_MODE
{
   GSC_DEMO_ONLY = 0,
   GSC_LIVE_ONLY = 1,
   GSC_BOTH      = 2
};

// ============================================================
// INPUT SETTINGS
// ============================================================

input group "SERVER CONNECTION"

input string Server_URL =
   "https://gold-trading-bot-1-15n5.onrender.com";

input string License_Key = "CHANGE_THIS_TEST_KEY";

input int Poll_Seconds = 3;
input int Request_Timeout_Ms = 5000;

input group "ACCOUNT PERMISSIONS"

input ENUM_GSC_ACCOUNT_MODE Account_Mode = GSC_BOTH;

input group "TRADE SETTINGS"

input double Fixed_Lot = 0.01;
input int Magic_Number = 889900;
input int Max_Spread_Points = 350;
input int Maximum_Slippage_Points = 30;

input bool Require_Protective_Stops = true;

input group "RISK PROTECTION"

input double Max_Equity_Drawdown_Percent = 20.0;
input double Minimum_Free_Margin = 5.0;

// ============================================================
// INTERNAL STATE
// ============================================================

string last_signal_id = "";
string global_signal_key = "";

bool request_in_progress = false;

// ============================================================
// ACCOUNT MODE CHECK
// ============================================================

bool IsAccountModeAllowed()
{
   ENUM_ACCOUNT_TRADE_MODE mode =
      (ENUM_ACCOUNT_TRADE_MODE)
      AccountInfoInteger(ACCOUNT_TRADE_MODE);

   if(Account_Mode == GSC_BOTH)
      return true;

   if(Account_Mode == GSC_DEMO_ONLY)
      return mode == ACCOUNT_TRADE_MODE_DEMO;

   if(Account_Mode == GSC_LIVE_ONLY)
      return mode == ACCOUNT_TRADE_MODE_REAL;

   return false;
}

// ============================================================
// INITIALIZATION
// ============================================================

int OnInit()
{
   if(StringLen(Server_URL) < 10)
   {
      Print("ERROR: Invalid server URL.");
      return INIT_PARAMETERS_INCORRECT;
   }

   if(StringLen(License_Key) < 5 ||
      License_Key == "CHANGE_THIS_TEST_KEY")
   {
      Print("ERROR: Configure your private license key.");
      return INIT_PARAMETERS_INCORRECT;
   }

   if(Fixed_Lot <= 0.0 ||
      Poll_Seconds < 1 ||
      Request_Timeout_Ms < 1000 ||
      Max_Spread_Points <= 0)
   {
      Print("ERROR: Invalid input settings.");
      return INIT_PARAMETERS_INCORRECT;
   }

   if(Max_Equity_Drawdown_Percent <= 0.0 ||
      Max_Equity_Drawdown_Percent > 100.0 ||
      Minimum_Free_Margin < 0.0)
   {
      Print("ERROR: Invalid risk settings.");
      return INIT_PARAMETERS_INCORRECT;
   }

   if(!IsAccountModeAllowed())
   {
      Print("BLOCKED: Current account is not allowed by Account_Mode.");
      return INIT_FAILED;
   }

   trade.SetExpertMagicNumber(Magic_Number);
   trade.SetDeviationInPoints(Maximum_Slippage_Points);
   trade.SetTypeFillingBySymbol(_Symbol);
   trade.SetAsyncMode(false);

   global_signal_key =
      "GSC_LAST_" +
      IntegerToString((long)AccountInfoInteger(ACCOUNT_LOGIN)) +
      "_" +
      IntegerToString(Magic_Number) +
      "_" +
      _Symbol;

   if(GlobalVariableCheck(global_signal_key))
   {
      last_signal_id =
         DoubleToString(
            GlobalVariableGet(global_signal_key),
            0
         );
   }

   if(!EventSetTimer(Poll_Seconds))
   {
      Print("ERROR: Could not start signal polling timer.");
      return INIT_FAILED;
   }

   Print("======================================");
   Print("GOLD SCALPER CLIENT INITIALIZED");
   Print("Account: ", AccountInfoInteger(ACCOUNT_LOGIN));
   Print("Symbol: ", _Symbol);
   Print("Server: ", Server_URL);
   Print("Account mode: ", EnumToString(Account_Mode));
   Print("======================================");

   return INIT_SUCCEEDED;
}

// ============================================================
// DEINITIALIZATION
// ============================================================

void OnDeinit(const int reason)
{
   EventKillTimer();

   Print("Gold Scalper Client stopped. Reason: ", reason);
}

// ============================================================
// TIMER
// ============================================================

void OnTimer()
{
   if(request_in_progress)
      return;

   if(!TerminalInfoInteger(TERMINAL_CONNECTED))
      return;

   request_in_progress = true;

   string url =
      Server_URL +
      "/api/v1/signal?key=" +
      License_Key;

   char post[];
   char result[];

   string response_headers;

   ArrayResize(post, 0);

   ResetLastError();

   int response = WebRequest(
      "GET",
      url,
      "",
      Request_Timeout_Ms,
      post,
      result,
      response_headers
   );

   if(response == -1)
   {
      Print("Signal request failed. Error: ", GetLastError());
      request_in_progress = false;
      return;
   }

   if(response != 200)
   {
      Print("Server returned HTTP status: ", response);
      request_in_progress = false;
      return;
   }

   string json = CharArrayToString(result);

   ProcessSignal(json);

   request_in_progress = false;
}

// ============================================================
// SIGNAL PROCESSING
// ============================================================

void ProcessSignal(string json)
{
   string signal_id =
      ExtractJsonValue(json, "signal_id");

   string action =
      ExtractJsonValue(json, "action");

   if(signal_id == "" || action == "")
   {
      Print("Rejected: Invalid signal response.");
      return;
   }

   StringToUpper(action);

   if(signal_id == last_signal_id)
      return;

   if(action == "NONE")
   {
      SaveSignalID(signal_id);
      return;
   }

   if(action == "BUY" || action == "SELL")
   {
      if(!IsAccountModeAllowed())
      {
         Print("Rejected: Account mode not permitted.");
         return;
      }

      string sl_text =
         ExtractJsonValue(json, "sl");

      string tp_text =
         ExtractJsonValue(json, "tp");

      if(sl_text == "" || tp_text == "")
      {
         Print("Rejected: SL or TP missing.");
         return;
      }

      double sl = StringToDouble(sl_text);
      double tp = StringToDouble(tp_text);

      if(!ValidateTradingConditions(action, sl, tp))
         return;

      ExecuteTrade(action, signal_id, sl, tp);
      return;
   }

   if(action == "CLOSE")
   {
      if(CloseAllBotPositions())
      {
         SaveSignalID(signal_id);
         Print("CLOSE instruction completed.");
      }
      else
      {
         Print("CLOSE instruction was not fully completed.");
      }

      return;
   }

   Print("Rejected: Unknown action: ", action);
}

// ============================================================
// RISK CHECK
// ============================================================

bool CheckRiskConditions()
{
   double balance =
      AccountInfoDouble(ACCOUNT_BALANCE);

   double equity =
      AccountInfoDouble(ACCOUNT_EQUITY);

   double free_margin =
      AccountInfoDouble(ACCOUNT_MARGIN_FREE);

   if(balance <= 0.0)
      return false;

   double drawdown =
      ((balance - equity) / balance) * 100.0;

   if(drawdown >= Max_Equity_Drawdown_Percent)
   {
      Print(
         "Trade rejected: Equity drawdown limit reached. ",
         drawdown,
         "%"
      );

      return false;
   }

   if(free_margin < Minimum_Free_Margin)
   {
      Print("Trade rejected: Minimum free margin not available.");
      return false;
   }

   return true;
}

// ============================================================
// VALIDATE TRADING CONDITIONS
// ============================================================

bool ValidateTradingConditions(
   string action,
   double sl,
   double tp
)
{
   if(!IsAccountModeAllowed())
   {
      Print("Rejected: Account mode not allowed.");
      return false;
   }

   if(!TerminalInfoInteger(TERMINAL_CONNECTED))
   {
      Print("Rejected: MT5 disconnected.");
      return false;
   }

   if(!TerminalInfoInteger(TERMINAL_TRADE_ALLOWED))
   {
      Print("Rejected: Automated trading disabled.");
      return false;
   }

   if(!MQLInfoInteger(MQL_TRADE_ALLOWED))
   {
      Print("Rejected: EA trading permission disabled.");
      return false;
   }

   if(!CheckRiskConditions())
      return false;

   long spread =
      SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);

   if(spread > Max_Spread_Points)
   {
      Print("Rejected: Spread too high: ", spread);
      return false;
   }

   MqlTick tick;

   if(!SymbolInfoTick(_Symbol, tick))
   {
      Print("Rejected: Market price unavailable.");
      return false;
   }

   if(Require_Protective_Stops)
   {
      if(sl <= 0.0 || tp <= 0.0)
      {
         Print("Rejected: Protective stops required.");
         return false;
      }

      if(action == "BUY" &&
         (sl >= tick.bid || tp <= tick.ask))
      {
         Print("Rejected: Invalid BUY SL/TP.");
         return false;
      }

      if(action == "SELL" &&
         (sl <= tick.ask || tp >= tick.bid))
      {
         Print("Rejected: Invalid SELL SL/TP.");
         return false;
      }

      long stop_level =
         SymbolInfoInteger(
            _Symbol,
            SYMBOL_TRADE_STOPS_LEVEL
         );

      double point =
         SymbolInfoDouble(_Symbol, SYMBOL_POINT);

      double minimum_distance =
         stop_level * point;

      if(action == "BUY" &&
         (tick.bid - sl < minimum_distance ||
          tp - tick.ask < minimum_distance))
      {
         Print("Rejected: BUY stops too close.");
         return false;
      }

      if(action == "SELL" &&
         (sl - tick.ask < minimum_distance ||
          tick.bid - tp < minimum_distance))
      {
         Print("Rejected: SELL stops too close.");
         return false;
      }
   }

   return true;
}

// ============================================================
// LOT NORMALIZATION
// ============================================================

double NormalizeLot(string symbol, double requested_lot)
{
   double minimum =
      SymbolInfoDouble(symbol, SYMBOL_VOLUME_MIN);

   double maximum =
      SymbolInfoDouble(symbol, SYMBOL_VOLUME_MAX);

   double step =
      SymbolInfoDouble(symbol, SYMBOL_VOLUME_STEP);

   if(step <= 0.0 || minimum <= 0.0 || maximum <= 0.0)
      return 0.0;

   double lot =
      MathMax(minimum, MathMin(maximum, requested_lot));

   lot = MathFloor(lot / step + 0.00000001) * step;

   int digits = 2;

   if(step < 0.01)
      digits = 3;

   if(step < 0.001)
      digits = 4;

   lot = NormalizeDouble(lot, digits);

   if(lot < minimum || lot > maximum)
      return 0.0;

   return lot;
}

// ============================================================
// EXECUTE TRADE
// ============================================================

void ExecuteTrade(
   string action,
   string signal_id,
   double sl,
   double tp
)
{
   if(!CheckRiskConditions())
      return;

   double lot =
      NormalizeLot(_Symbol, Fixed_Lot);

   if(lot <= 0.0)
   {
      Print("Rejected: Invalid lot size.");
      return;
   }

   MqlTick tick;

   if(!SymbolInfoTick(_Symbol, tick))
      return;

   ENUM_ORDER_TYPE order_type =
      action == "BUY" ?
      ORDER_TYPE_BUY :
      ORDER_TYPE_SELL;

   double price =
      action == "BUY" ?
      tick.ask :
      tick.bid;

   double required_margin = 0.0;

   if(!OrderCalcMargin(
      order_type,
      _Symbol,
      lot,
      price,
      required_margin))
   {
      Print("Rejected: Margin calculation failed.");
      return;
   }

   if(AccountInfoDouble(ACCOUNT_MARGIN_FREE) <
      required_margin + Minimum_Free_Margin)
   {
      Print("Rejected: Insufficient free margin.");
      return;
   }

   string comment =
      "GSC_" + signal_id;

   bool executed = false;

   if(action == "BUY")
   {
      executed = trade.Buy(
         lot,
         _Symbol,
         0.0,
         sl,
         tp,
         comment
      );
   }
   else
   {
      executed = trade.Sell(
         lot,
         _Symbol,
         0.0,
         sl,
         tp,
         comment
      );
   }

   uint retcode = trade.ResultRetcode();

   if(executed &&
      (retcode == TRADE_RETCODE_DONE ||
       retcode == TRADE_RETCODE_DONE_PARTIAL ||
       retcode == TRADE_RETCODE_PLACED))
   {
      SaveSignalID(signal_id);

      Print(
         action,
         " accepted. Lot: ",
         lot,
         " Signal: ",
         signal_id
      );
   }
   else
   {
      Print(
         "Trade failed. Retcode: ",
         retcode,
         " ",
         trade.ResultRetcodeDescription()
      );
   }
}

// ============================================================
// CLOSE ONLY THIS CLIENT'S POSITIONS
// ============================================================

bool CloseAllBotPositions()
{
   bool all_closed = true;

   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);

      if(ticket == 0)
         continue;

      if(!PositionSelectByTicket(ticket))
         continue;

      string symbol =
         PositionGetString(POSITION_SYMBOL);

      long magic =
         PositionGetInteger(POSITION_MAGIC);

      if(symbol != _Symbol || magic != Magic_Number)
         continue;

      bool result =
         trade.PositionClose(ticket);

      uint retcode = trade.ResultRetcode();

      if(!result ||
         (retcode != TRADE_RETCODE_DONE &&
          retcode != TRADE_RETCODE_DONE_PARTIAL))
      {
         Print(
            "Close failed for position ",
            ticket,
            ": ",
            trade.ResultRetcodeDescription()
         );

         all_closed = false;
      }
      else
      {
         Print("Closed position: ", ticket);
      }
   }

   return all_closed;
}

// ============================================================
// SAVE PROCESSED SIGNAL ID
// ============================================================

void SaveSignalID(string signal_id)
{
   last_signal_id = signal_id;

   // This prototype requires numeric, increasing signal IDs.
   double numeric_id =
      StringToDouble(signal_id);

   if(numeric_id > 0.0)
   {
      GlobalVariableSet(
         global_signal_key,
         numeric_id
      );
   }
}

// ============================================================
// SIMPLE JSON VALUE EXTRACTOR
// Supports flat JSON string and numeric values.
// ============================================================

string ExtractJsonValue(string json, string key)
{
   string search = "\"" + key + "\"";

   int position =
      StringFind(json, search);

   if(position < 0)
      return "";

   position =
      StringFind(json, ":", position);

   if(position < 0)
      return "";

   position++;

   int length = StringLen(json);

   while(position < length)
   {
      ushort c =
         StringGetCharacter(json, position);

      if(c != ' ' && c != '\t' &&
         c != '\r' && c != '\n')
         break;

      position++;
   }

   if(position >= length)
      return "";

   ushort first =
      StringGetCharacter(json, position);

   if(first == '"')
   {
      position++;

      int end =
         StringFind(json, "\"", position);

      if(end < 0)
         return "";

      return StringSubstr(
         json,
         position,
         end - position
      );
   }

   int end = position;

   while(end < length)
   {
      ushort c =
         StringGetCharacter(json, end);

      if(c == ',' || c == '}' ||
         c == ' ' || c == '\r' || c == '\n')
         break;

      end++;
   }

   return StringSubstr(
      json,
      position,
      end - position
   );
}
