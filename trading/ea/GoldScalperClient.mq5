//+------------------------------------------------------------------+
//| GOLD SCALPER AI                                                  |
//| File: GoldScalperClient.mq5                                      |
//| Version: 2.00                                                    |
//| Purpose: MT5 receiver for Python/Render signal server            |
//+------------------------------------------------------------------+

#property strict
#property version   "2.00"
#property description "Gold Scalper AI - MT5 Signal Receiver"

#include <Trade/Trade.mqh>

CTrade trade;

//====================================================================
// ACCOUNT MODE
//====================================================================

enum ENUM_GSC_ACCOUNT_MODE
{
   GSC_DEMO_ONLY = 0,
   GSC_LIVE_ONLY = 1,
   GSC_BOTH      = 2
};

//====================================================================
// INPUT SETTINGS
//====================================================================

input group "SERVER CONNECTION"

input string Server_URL =
   "https://gold-trading-bot-1-15n5.onrender.com";

input string License_Key = "CHANGE_THIS_TEST_KEY";

input int Poll_Seconds = 3;
input int Request_Timeout_Ms = 10000;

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

//====================================================================
// INTERNAL STATE
//====================================================================

string last_signal_id = "";
string signal_storage_file = "";

bool request_in_progress = false;

//====================================================================
// ACCOUNT MODE
//====================================================================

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

//====================================================================
// URL ENCODING
//====================================================================

string UrlEncode(string value)
{
   uchar bytes[];

   int count = StringToCharArray(
      value,
      bytes,
      0,
      WHOLE_ARRAY,
      CP_UTF8
   );

   string output = "";

   for(int i = 0; i < count - 1; i++)
   {
      uchar c = bytes[i];

      bool safe =
         (c >= 'A' && c <= 'Z') ||
         (c >= 'a' && c <= 'z') ||
         (c >= '0' && c <= '9') ||
         c == '-' ||
         c == '_' ||
         c == '.' ||
         c == '~';

      if(safe)
      {
         output += CharToString((uchar)c);
      }
      else
      {
         output += StringFormat("%%%02X", (int)c);
      }
   }

   return output;
}

//====================================================================
// SIGNAL ID STORAGE
//====================================================================

void LoadSignalID()
{
   last_signal_id = "";

   if(!FileIsExist(signal_storage_file))
      return;

   int handle = FileOpen(
      signal_storage_file,
      FILE_READ | FILE_TXT | FILE_ANSI
   );

   if(handle == INVALID_HANDLE)
   {
      Print(
         "Could not load saved signal ID. Error: ",
         GetLastError()
      );

      return;
   }

   last_signal_id = FileReadString(handle);

   FileClose(handle);
}

bool SaveSignalID(string signal_id)
{
   if(signal_id == "")
      return false;

   int handle = FileOpen(
      signal_storage_file,
      FILE_WRITE | FILE_TXT | FILE_ANSI
   );

   if(handle == INVALID_HANDLE)
   {
      Print(
         "Could not save signal ID. Error: ",
         GetLastError()
      );

      return false;
   }

   FileWriteString(handle, signal_id);
   FileFlush(handle);
   FileClose(handle);

   last_signal_id = signal_id;

   return true;
}

//====================================================================
// JSON EXTRACTION
// Supports ordinary flat JSON string and numeric values.
// Handles escaped quotation marks in string values.
//====================================================================

string ExtractJsonValue(string json, string key)
{
   string search = "\"" + key + "\"";

   int position = StringFind(json, search);

   if(position < 0)
      return "";

   position = StringFind(json, ":", position);

   if(position < 0)
      return "";

   position++;

   int length = StringLen(json);

   while(position < length)
   {
      ushort c = StringGetCharacter(json, position);

      if(c != ' ' &&
         c != '\t' &&
         c != '\r' &&
         c != '\n')
      {
         break;
      }

      position++;
   }

   if(position >= length)
      return "";

   ushort first = StringGetCharacter(json, position);

   // Quoted string
   if(first == '"')
   {
      position++;

      string output = "";
      bool escaped = false;

      for(int i = position; i < length; i++)
      {
         ushort c = StringGetCharacter(json, i);

         if(escaped)
         {
            if(c == '"' || c == '\\' || c == '/')
               output += ShortToString(c);
            else if(c == 'n')
               output += "\n";
            else if(c == 'r')
               output += "\r";
            else if(c == 't')
               output += "\t";
            else
               output += "\\" + ShortToString(c);

            escaped = false;
            continue;
         }

         if(c == '\\')
         {
            escaped = true;
            continue;
         }

         if(c == '"')
            return output;

         output += ShortToString(c);
      }

      return "";
   }

   // Numeric, boolean or null value
   int end = position;

   while(end < length)
   {
      ushort c = StringGetCharacter(json, end);

      if(c == ',' ||
         c == '}' ||
         c == ']' ||
         c == ' ' ||
         c == '\r' ||
         c == '\n' ||
         c == '\t')
      {
         break;
      }

      end++;
   }

   if(end <= position)
      return "";

   return StringSubstr(json, position, end - position);
}

//====================================================================
// LOT NORMALIZATION
//====================================================================

int GetVolumeDigits(double step)
{
   for(int digits = 0; digits <= 8; digits++)
   {
      if(MathAbs(step - NormalizeDouble(step, digits)) < 0.00000001)
         return digits;
   }

   return 8;
}

double NormalizeLot(string symbol, double requested_lot)
{
   double minimum =
      SymbolInfoDouble(symbol, SYMBOL_VOLUME_MIN);

   double maximum =
      SymbolInfoDouble(symbol, SYMBOL_VOLUME_MAX);

   double step =
      SymbolInfoDouble(symbol, SYMBOL_VOLUME_STEP);

   if(step <= 0.0 ||
      minimum <= 0.0 ||
      maximum <= 0.0 ||
      requested_lot <= 0.0)
   {
      return 0.0;
   }

   double lot = MathMax(
      minimum,
      MathMin(maximum, requested_lot)
   );

   lot = MathFloor(
      lot / step + 0.00000001
   ) * step;

   lot = NormalizeDouble(
      lot,
      GetVolumeDigits(step)
   );

   if(lot < minimum || lot > maximum)
      return 0.0;

   return lot;
}

//====================================================================
// RISK VALIDATION
//====================================================================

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
         "Trade rejected: Equity drawdown limit reached: ",
         DoubleToString(drawdown, 2),
         "%"
      );

      return false;
   }

   if(free_margin < Minimum_Free_Margin)
   {
      Print("Trade rejected: Minimum free margin unavailable.");
      return false;
   }

   return true;
}

//====================================================================
// TRADE CONDITIONS
//====================================================================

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
      Print("Rejected: Terminal disconnected.");
      return false;
   }

   if(!TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) ||
      !MQLInfoInteger(MQL_TRADE_ALLOWED))
   {
      Print("Rejected: Automated trading is disabled.");
      return false;
   }

   if(!CheckRiskConditions())
      return false;

   long trade_mode =
      SymbolInfoInteger(_Symbol, SYMBOL_TRADE_MODE);

   if(trade_mode == SYMBOL_TRADE_MODE_DISABLED ||
      trade_mode == SYMBOL_TRADE_MODE_CLOSEONLY)
   {
      Print("Rejected: Symbol does not allow new trades.");
      return false;
   }

   long spread =
      SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);

   if(Max_Spread_Points > 0 &&
      spread > Max_Spread_Points)
   {
      Print("Rejected: Spread exceeds configured limit: ", spread);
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
         Print("Rejected: Protective SL/TP required.");
         return false;
      }

      if(action == "BUY")
      {
         if(sl >= tick.bid || tp <= tick.ask)
         {
            Print("Rejected: Invalid BUY SL/TP.");
            return false;
         }
      }
      else if(action == "SELL")
      {
         if(sl <= tick.ask || tp >= tick.bid)
         {
            Print("Rejected: Invalid SELL SL/TP.");
            return false;
         }
      }

      double point =
         SymbolInfoDouble(_Symbol, SYMBOL_POINT);

      int digits =
         (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);

      long stop_level =
         SymbolInfoInteger(
            _Symbol,
            SYMBOL_TRADE_STOPS_LEVEL
         );

      long freeze_level =
         SymbolInfoInteger(
            _Symbol,
            SYMBOL_TRADE_FREEZE_LEVEL
         );

      long required_level =
         MathMax(stop_level, freeze_level);

      double minimum_distance =
         required_level * point;

      sl = NormalizeDouble(sl, digits);
      tp = NormalizeDouble(tp, digits);

      if(action == "BUY")
      {
         if(tick.bid - sl < minimum_distance ||
            tp - tick.ask < minimum_distance)
         {
            Print("Rejected: BUY protective stops too close.");
            return false;
         }
      }
      else
      {
         if(sl - tick.ask < minimum_distance ||
            tick.bid - tp < minimum_distance)
         {
            Print("Rejected: SELL protective stops too close.");
            return false;
         }
      }
   }

   return true;
}

//====================================================================
// TRADE EXECUTION
//====================================================================

bool IsSuccessfulTradeRetcode(uint retcode)
{
   return (
      retcode == TRADE_RETCODE_DONE ||
      retcode == TRADE_RETCODE_DONE_PARTIAL ||
      retcode == TRADE_RETCODE_PLACED
   );
}

bool ExecuteTrade(
   string action,
   string signal_id,
   double sl,
   double tp
)
{
   if(!ValidateTradingConditions(action, sl, tp))
      return false;

   double lot = NormalizeLot(_Symbol, Fixed_Lot);

   if(lot <= 0.0)
   {
      Print("Rejected: Invalid normalized lot size.");
      return false;
   }

   MqlTick tick;

   if(!SymbolInfoTick(_Symbol, tick))
      return false;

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
      return false;
   }

   if(AccountInfoDouble(ACCOUNT_MARGIN_FREE) <
      required_margin + Minimum_Free_Margin)
   {
      Print("Rejected: Insufficient free margin.");
      return false;
   }

   int digits =
      (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);

   sl = NormalizeDouble(sl, digits);
   tp = NormalizeDouble(tp, digits);

   string comment = "GSC_" + signal_id;

   bool submitted = false;

   ResetLastError();

   if(action == "BUY")
   {
      submitted = trade.Buy(
         lot,
         _Symbol,
         0.0,
         sl,
         tp,
         comment
      );
   }
   else if(action == "SELL")
   {
      submitted = trade.Sell(
         lot,
         _Symbol,
         0.0,
         sl,
         tp,
         comment
      );
   }

   uint retcode = trade.ResultRetcode();

   if(!submitted || !IsSuccessfulTradeRetcode(retcode))
   {
      Print(
         "Trade submission failed. Retcode: ",
         retcode,
         " ",
         trade.ResultRetcodeDescription(),
         " Error: ",
         GetLastError()
      );

      return false;
   }

   Print(
      action,
      " accepted by broker. Lot: ",
      DoubleToString(lot, GetVolumeDigits(
         SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP)
      )),
      " Signal: ",
      signal_id,
      " Retcode: ",
      retcode
   );

   return true;
}

//====================================================================
// CLOSE ONLY THIS EA'S POSITIONS ON THIS SYMBOL
//====================================================================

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

      ResetLastError();

      bool submitted =
         trade.PositionClose(ticket);

      uint retcode = trade.ResultRetcode();

      if(!submitted || !IsSuccessfulTradeRetcode(retcode))
      {
         Print(
            "Close failed for position ",
            ticket,
            ". Retcode: ",
            retcode,
            " ",
            trade.ResultRetcodeDescription()
         );

         all_closed = false;
      }
      else
      {
         Print("Close request accepted for position: ", ticket);
      }
   }

   // Verify that no matching positions remain.
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);

      if(ticket == 0)
         continue;

      if(!PositionSelectByTicket(ticket))
         continue;

      if(PositionGetString(POSITION_SYMBOL) == _Symbol &&
         PositionGetInteger(POSITION_MAGIC) == Magic_Number)
      {
         all_closed = false;
      }
   }

   return all_closed;
}

//====================================================================
// SIGNAL PROCESSING
//====================================================================

void ProcessSignal(string json)
{
   string signal_id =
      ExtractJsonValue(json, "signal_id");

   string action =
      ExtractJsonValue(json, "action");

   if(signal_id == "" || action == "")
   {
      Print("Rejected: Signal response missing required fields.");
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
      string sl_text =
         ExtractJsonValue(json, "sl");

      string tp_text =
         ExtractJsonValue(json, "tp");

      if(sl_text == "" || tp_text == "")
      {
         Print("Rejected: Signal is missing SL or TP.");
         return;
      }

      double sl = StringToDouble(sl_text);
      double tp = StringToDouble(tp_text);

      if(!ExecuteTrade(action, signal_id, sl, tp))
         return;

      // Only save after broker accepts the trade request.
      SaveSignalID(signal_id);

      return;
   }

   if(action == "CLOSE")
   {
      if(CloseAllBotPositions())
      {
         SaveSignalID(signal_id);
         Print("CLOSE instruction completed and verified.");
      }
      else
      {
         Print("CLOSE instruction incomplete. Signal will be retried.");
      }

      return;
   }

   Print("Rejected: Unknown server action: ", action);
}

//====================================================================
// SIGNAL POLLING
//====================================================================

void PollSignalServer()
{
   if(request_in_progress)
      return;

   if(!TerminalInfoInteger(TERMINAL_CONNECTED))
      return;

   if(!IsAccountModeAllowed())
      return;

   request_in_progress = true;

   string base_url = Server_URL;

   // Remove trailing slash.
   while(StringLen(base_url) > 0 &&
         StringSubstr(base_url, StringLen(base_url) - 1) == "/")
   {
      base_url = StringSubstr(
         base_url,
         0,
         StringLen(base_url) - 1
      );
   }

   string url =
      base_url +
      "/api/v1/signal?key=" +
      UrlEncode(License_Key);

   char post[];
   char response_data[];

   string response_headers;

   ArrayResize(post, 0);

   string headers =
      "Accept: application/json\r\n";

   ResetLastError();

   int response = WebRequest(
      "GET",
      url,
      headers,
      Request_Timeout_Ms,
      post,
      response_data,
      response_headers
   );

   if(response == -1)
   {
      Print(
         "Signal request failed. Error: ",
         GetLastError(),
         ". Check MT5 WebRequest allowed URLs."
      );

      request_in_progress = false;
      return;
   }

   if(response != 200)
   {
      Print("Signal server HTTP status: ", response);

      request_in_progress = false;
      return;
   }

   string json = CharArrayToString(
      response_data,
      0,
      -1,
      CP_UTF8
   );

   if(StringLen(json) == 0)
   {
      Print("Rejected: Empty response from signal server.");

      request_in_progress = false;
      return;
   }

   ProcessSignal(json);

   request_in_progress = false;
}

//====================================================================
// INITIALIZATION
//====================================================================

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
      Print("ERROR: Configure your valid license key.");
      return INIT_PARAMETERS_INCORRECT;
   }

   if(Poll_Seconds < 1 ||
      Request_Timeout_Ms < 1000 ||
      Fixed_Lot <= 0.0 ||
      Maximum_Slippage_Points < 0)
   {
      Print("ERROR: Invalid input settings.");
      return INIT_PARAMETERS_INCORRECT;
   }

   if(Max_Equity_Drawdown_Percent <= 0.0 ||
      Max_Equity_Drawdown_Percent > 100.0 ||
      Minimum_Free_Margin < 0.0 ||
      Max_Spread_Points < 0)
   {
      Print("ERROR: Invalid risk settings.");
      return INIT_PARAMETERS_INCORRECT;
   }

   if(!IsAccountModeAllowed())
   {
      Print("BLOCKED: Current account mode is not permitted.");
      return INIT_FAILED;
   }

   if(!SymbolSelect(_Symbol, true))
   {
      Print("ERROR: Could not select symbol: ", _Symbol);
      return INIT_FAILED;
   }

   trade.SetExpertMagicNumber(Magic_Number);
   trade.SetDeviationInPoints(Maximum_Slippage_Points);
   trade.SetTypeFillingBySymbol(_Symbol);
   trade.SetAsyncMode(false);

   signal_storage_file =
      "GSC_SIGNAL_" +
      IntegerToString((long)AccountInfoInteger(ACCOUNT_LOGIN)) +
      "_" +
      IntegerToString(Magic_Number) +
      "_" +
      _Symbol +
      ".dat";

   LoadSignalID();

   if(!EventSetTimer(Poll_Seconds))
   {
      Print(
         "ERROR: Could not start polling timer. Error: ",
         GetLastError()
      );

      return INIT_FAILED;
   }

   Print("========================================");
   Print("GOLD SCALPER CLIENT INITIALIZED");
   Print("Account: ", AccountInfoInteger(ACCOUNT_LOGIN));
   Print("Symbol: ", _Symbol);
   Print("Server: ", Server_URL);
   Print("Magic: ", Magic_Number);
   Print("Account mode: ", EnumToString(Account_Mode));
   Print("Previous signal: ", last_signal_id);
   Print("Polling interval: ", Poll_Seconds);
   Print("========================================");

   return INIT_SUCCEEDED;
}

//====================================================================
// DEINITIALIZATION
//====================================================================

void OnDeinit(const int reason)
{
   EventKillTimer();

   Print(
      "Gold Scalper Client stopped. Reason: ",
      reason
   );
}

//====================================================================
// TIMER
//====================================================================

void OnTimer()
{
   PollSignalServer();
}

//+------------------------------------------------------------------+
