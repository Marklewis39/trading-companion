//+------------------------------------------------------------------+
//| TradeGuard.mq5                                                   |
//| Closes the Trading Companion's own trades when their time is up  |
//| and the app has not done it (closed, crashed, or cut off).       |
//|                                                                  |
//| It can only CLOSE. It never opens a trade, never changes a stop, |
//| and does nothing on a real-money account.                        |
//| A trade is closed only when all of this is true:                 |
//|   - demo account                                                 |
//|   - the trade carries the app's own number (magic)               |
//|   - the app listed exactly this position and symbol              |
//|   - its closing time passed GRACE seconds ago                    |
//| The list: Common\Files\companion\guard_<login>.txt               |
//| No DLLs, no web requests. Put it on ONE chart, any symbol.       |
//+------------------------------------------------------------------+
#property copyright   "Trading Companion (personal use)"
#property version     "1.00"
#property description "Closes the companion app's demo trades on time if the app is down. Cannot open trades."

#include <Trade\Trade.mqh>

#define MAGIC 7204100   // Mt5Settings.magic in the app
#define GRACE 120       // seconds the app gets to close the trade itself
#define RETRY 30        // seconds between tries when a close fails
#define LBL "TCG_STATUS"

CTrade   g_trade;
datetime g_next = 0;    // no new try before this moment
string   g_note = "";   // last result, shown on the chart

//+------------------------------------------------------------------+
int OnInit()
  {
   g_trade.SetExpertMagicNumber(MAGIC);
   g_trade.SetDeviationInPoints(50);
   ObjectCreate(0, LBL, OBJ_LABEL, 0, 0, 0);
   ObjectSetInteger(0, LBL, OBJPROP_CORNER, CORNER_LEFT_LOWER);
   ObjectSetInteger(0, LBL, OBJPROP_ANCHOR, ANCHOR_LEFT_LOWER);
   ObjectSetInteger(0, LBL, OBJPROP_XDISTANCE, 10);
   ObjectSetInteger(0, LBL, OBJPROP_YDISTANCE, 10);
   ObjectSetInteger(0, LBL, OBJPROP_FONTSIZE, 9);
   ObjectSetInteger(0, LBL, OBJPROP_SELECTABLE, false);
   EventSetTimer(1);
   OnTimer();
   return(INIT_SUCCEEDED);
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
   ObjectDelete(0, LBL);
   ChartRedraw();
  }

//+------------------------------------------------------------------+
void Show(const string text, const color c)
  {
   string full = "Trade guard: " + text + (g_note == "" ? "" : "  |  " + g_note);
   if(StringLen(full) > 63)
      full = StringSubstr(full, 0, 63);   // MT5 cuts a label there
   if(ObjectGetString(0, LBL, OBJPROP_TEXT) == full)
      return;
   ObjectSetString(0, LBL, OBJPROP_TEXT, full);
   ObjectSetInteger(0, LBL, OBJPROP_COLOR, c);
   ChartRedraw();
  }

//+------------------------------------------------------------------+
//| The app's list. False when it is missing, damaged or incomplete. |
//+------------------------------------------------------------------+
bool ReadList(string &rows[])
  {
   ArrayResize(rows, 0);
   string file = StringFormat("companion\\guard_%I64d.txt", AccountInfoInteger(ACCOUNT_LOGIN));
   if(!FileIsExist(file, FILE_COMMON))
      return(false);
   int h = FileOpen(file, FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON | FILE_SHARE_READ | FILE_SHARE_WRITE, 0, CP_UTF8);
   if(h == INVALID_HANDLE)
      return(false);                       // being replaced right now: next second
   bool good = !FileIsEnding(h) && FileReadString(h) == "TC-GUARD 1";
   bool ended = false;
   while(good && !ended && !FileIsEnding(h))
     {
      string row = FileReadString(h);
      ended = row == "END";
      if(!ended)
        {
         int n = ArraySize(rows);
         ArrayResize(rows, n + 1);
         rows[n] = row;
        }
     }
   FileClose(h);
   return(good && ended);
  }

//+------------------------------------------------------------------+
void OnTimer()
  {
   if(AccountInfoInteger(ACCOUNT_TRADE_MODE) != ACCOUNT_TRADE_MODE_DEMO)
     {
      Show("off, this is not a demo account", clrTomato);
      return;
     }
   if(!TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) || !MQLInfoInteger(MQL_TRADE_ALLOWED))
     {
      Show("BLOCKED, switch on Algo Trading", clrTomato);
      return;
     }
   if(!TerminalInfoInteger(TERMINAL_CONNECTED))
     {
      Show("no connection to the broker", clrTomato);
      return;
     }
   string rows[];
   if(!ReadList(rows))
     {
      Show("waiting for the app's list", clrGoldenrod);
      return;
     }
   int watched = 0;
   long now = (long)TimeGMT();
   for(int i = 0; i < ArraySize(rows); i++)
     {
      string part[];
      if(StringSplit(rows[i], '|', part) != 3)
         continue;
      ulong ticket = (ulong)StringToInteger(part[0]);
      long by = StringToInteger(part[2]);
      if(ticket == 0 || by < 1700000000)     // unreadable: never guess a closing time
         continue;
      if(!PositionSelectByTicket(ticket))
         continue;                           // closed already
      if(PositionGetInteger(POSITION_MAGIC) != MAGIC || PositionGetString(POSITION_SYMBOL) != part[1])
         continue;                           // not the trade the app meant
      watched++;
      if(now >= by + GRACE && TimeGMT() >= g_next)
         Close(ticket, part[1]);
     }
   if(watched == 0)
      Show("on, no timed trades open", clrMediumSeaGreen);
   else
      Show(StringFormat("on, watching %d trade(s)", watched), clrMediumSeaGreen);
  }

//+------------------------------------------------------------------+
void Close(const ulong ticket, const string symbol)
  {
   g_trade.SetTypeFillingBySymbol(symbol);
   bool sent = g_trade.PositionClose(ticket);
   uint code = g_trade.ResultRetcode();
   g_next = TimeGMT() + 5;                   // let the broker finish before asking again
   if(sent && (code == TRADE_RETCODE_DONE || code == TRADE_RETCODE_PLACED))
     {
      g_note = "closed " + symbol + " on time";
      PrintFormat("TradeGuard: closed %s #%I64u, the app had not closed it in time", symbol, ticket);
      return;
     }
   g_next = TimeGMT() + RETRY;               // market shut, no price, ...: keep trying
   g_note = StringFormat("close failed (%u), retrying", code);
   PrintFormat("TradeGuard: could not close %s #%I64u: %u %s", symbol, ticket, code, g_trade.ResultRetcodeDescription());
  }
//+------------------------------------------------------------------+
