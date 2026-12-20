//+------------------------------------------------------------------+
//| CompanionOverlay.mq5                                             |
//| Draws the Trading Companion's plan on your own MT5 chart (T29):  |
//| entry / stop / target lines with money values, S/R zones, the    |
//| next news event and a verdict label.                             |
//|                                                                  |
//| An INDICATOR, not an Expert Advisor: it cannot trade.            |
//| No DLLs, no web requests: it only reads one file from            |
//|   Common\Files\companion\<login>_<chart symbol>.json             |
//| written by the core. All objects start with "CMP_" and are       |
//| removed when the indicator is removed.                           |
//+------------------------------------------------------------------+
#property copyright   "Trading Companion (personal use)"
#property version     "1.00"
#property description "Draws the companion app's trade plan on this chart. Cannot place trades."
#property indicator_chart_window
#property indicator_plots 0

input int   InpPollSeconds = 1;              // Check for a new plan every N seconds
input color InpEntryColor  = clrDodgerBlue;  // Entry line
input color InpStopColor   = clrTomato;      // Stop-loss line
input color InpTargetColor = clrMediumSeaGreen; // Target line
input color InpZoneColor   = C'60,70,100';   // Support / resistance zones
input color InpEventColor  = clrGoldenrod;   // Next news event

#define PFX "CMP_"

string   g_file = "";
datetime g_lastModified = 0;
long     g_lastSize = -1;

//+------------------------------------------------------------------+
int OnInit()
  {
   g_file = StringFormat("companion\\%I64d_%s.json", AccountInfoInteger(ACCOUNT_LOGIN), SafeName(_Symbol));
   EventSetTimer(MathMax(1, InpPollSeconds));
   Refresh(true);
   return(INIT_SUCCEEDED);
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
   ObjectsDeleteAll(0, PFX);
   ChartRedraw();
  }

int OnCalculate(const int rates_total, const int prev_calculated, const int begin, const double &price[])
  {
   return(rates_total);
  }

void OnTimer()
  {
   Refresh(false);
  }

//+------------------------------------------------------------------+
//| Same character rule as the core's file_name()                    |
//+------------------------------------------------------------------+
string SafeName(string s)
  {
   string out = "";
   for(int i = 0; i < StringLen(s); i++)
     {
      ushort c = StringGetCharacter(s, i);
      bool ok = (c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
                c == '.' || c == '_' || c == '#' || c == '+' || c == '-';
      out += ok ? ShortToString(c) : "_";
     }
   return(out);
  }

//+------------------------------------------------------------------+
void Refresh(bool force)
  {
   if(!FileIsExist(g_file, FILE_COMMON))
     {
      if(g_lastSize != -1 || force)
        {
         ObjectsDeleteAll(0, PFX);   // the core cleared the plan
         ChartRedraw();
        }
      g_lastSize = -1;
      return;
     }
   datetime modified = (datetime)FileGetInteger(g_file, FILE_MODIFY_DATE, true);
   long size = FileGetInteger(g_file, FILE_SIZE, true);
   if(!force && modified == g_lastModified && size == g_lastSize)
     {
      UpdateAgeLabel();
      return;
     }
   int h = FileOpen(g_file, FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON | FILE_SHARE_READ | FILE_SHARE_WRITE, 0, CP_UTF8);
   if(h == INVALID_HANDLE)
      return;                        // being replaced right now: try again next second
   string json = "";
   while(!FileIsEnding(h))
      json += FileReadString(h);
   FileClose(h);
   if(StringLen(json) < 10)
      return;
   g_lastModified = modified;
   g_lastSize = size;
   Draw(json);
  }

//+------------------------------------------------------------------+
//| Minimal JSON helpers for the core's fixed, flat format           |
//+------------------------------------------------------------------+
int KeyPos(const string json, const string key, int from = 0)
  {
   int p = StringFind(json, "\"" + key + "\":", from);
   return(p < 0 ? -1 : p + StringLen(key) + 3);
  }

string Section(const string json, const string key)
  {
   int p = KeyPos(json, key);
   if(p < 0 || StringSubstr(json, p, 4) == "null")
      return("");
   ushort open = StringGetCharacter(json, p);
   ushort close = open == '{' ? '}' : (open == '[' ? ']' : 0);
   if(close == 0)
      return("");
   int depth = 0;
   for(int i = p; i < StringLen(json); i++)
     {
      ushort c = StringGetCharacter(json, i);
      if(c == open)
         depth++;
      else
         if(c == close && --depth == 0)
            return(StringSubstr(json, p, i - p + 1));
     }
   return("");
  }

string Str(const string json, const string key)
  {
   int p = KeyPos(json, key);
   if(p < 0 || StringGetCharacter(json, p) != '"')
      return("");
   int e = StringFind(json, "\"", p + 1);
   return(e < 0 ? "" : StringSubstr(json, p + 1, e - p - 1));
  }

double Num(const string json, const string key, double fallback = EMPTY_VALUE)
  {
   int p = KeyPos(json, key);
   if(p < 0 || StringSubstr(json, p, 4) == "null")
      return(fallback);
   int e = p;
   while(e < StringLen(json))
     {
      ushort c = StringGetCharacter(json, e);
      if(c == ',' || c == '}' || c == ']')
         break;
      e++;
     }
   return(StringToDouble(StringSubstr(json, p, e - p)));
  }

datetime IsoUtc(const string iso)
  {
   // "2026-12-15T13:30:00+00:00" -> "2026.12.15 13:30:00"
   if(StringLen(iso) < 19)
      return(0);
   string s = StringSubstr(iso, 0, 19);
   StringReplace(s, "-", ".");
   StringReplace(s, "T", " ");
   return(StringToTime(s));
  }

datetime UtcToServer(datetime utc)
  {
   return(utc + (TimeTradeServer() - TimeGMT()));  // chart time axis is server time
  }

//+------------------------------------------------------------------+
//| Drawing                                                          |
//+------------------------------------------------------------------+
void HLine(const string name, double price, color clr, ENUM_LINE_STYLE style, const string text)
  {
   string n = PFX + name;
   if(ObjectFind(0, n) < 0)
      ObjectCreate(0, n, OBJ_HLINE, 0, 0, price);
   ObjectSetDouble(0, n, OBJPROP_PRICE, price);
   ObjectSetInteger(0, n, OBJPROP_COLOR, clr);
   ObjectSetInteger(0, n, OBJPROP_STYLE, style);
   ObjectSetInteger(0, n, OBJPROP_WIDTH, 2);
   ObjectSetInteger(0, n, OBJPROP_SELECTABLE, false);
   ObjectSetInteger(0, n, OBJPROP_BACK, true);
   ObjectSetString(0, n, OBJPROP_TOOLTIP, text);
   string t = n + "_T";
   datetime x = iTime(_Symbol, _Period, 0) + PeriodSeconds() * 2;
   if(ObjectFind(0, t) < 0)
      ObjectCreate(0, t, OBJ_TEXT, 0, x, price);
   ObjectMove(0, t, 0, x, price);
   ObjectSetString(0, t, OBJPROP_TEXT, text);
   ObjectSetInteger(0, t, OBJPROP_COLOR, clr);
   ObjectSetInteger(0, t, OBJPROP_FONTSIZE, 9);
   ObjectSetInteger(0, t, OBJPROP_ANCHOR, ANCHOR_LEFT_LOWER);
   ObjectSetInteger(0, t, OBJPROP_SELECTABLE, false);
  }

void Label(const string text, color clr)
  {
   string n = PFX + "VERDICT";
   if(ObjectFind(0, n) < 0)
      ObjectCreate(0, n, OBJ_LABEL, 0, 0, 0);
   ObjectSetInteger(0, n, OBJPROP_CORNER, CORNER_RIGHT_UPPER);
   ObjectSetInteger(0, n, OBJPROP_ANCHOR, ANCHOR_RIGHT_UPPER);
   ObjectSetInteger(0, n, OBJPROP_XDISTANCE, 12);
   ObjectSetInteger(0, n, OBJPROP_YDISTANCE, 24);
   ObjectSetInteger(0, n, OBJPROP_FONTSIZE, 11);
   ObjectSetString(0, n, OBJPROP_FONT, "Segoe UI Semibold");
   ObjectSetInteger(0, n, OBJPROP_COLOR, clr);
   ObjectSetString(0, n, OBJPROP_TEXT, text);
   ObjectSetInteger(0, n, OBJPROP_SELECTABLE, false);
  }

string g_expires = "";

void UpdateAgeLabel()
  {
   if(g_expires == "" || ObjectFind(0, PFX + "VERDICT") < 0)
      return;
   if(TimeGMT() > IsoUtc(g_expires))
     {
      string t = ObjectGetString(0, PFX + "VERDICT", OBJPROP_TEXT);
      if(StringFind(t, "(old plan)") < 0)
        {
         ObjectSetString(0, PFX + "VERDICT", OBJPROP_TEXT, t + " (old plan)");
         ObjectSetInteger(0, PFX + "VERDICT", OBJPROP_COLOR, clrGray);
         ChartRedraw();
        }
     }
  }

void Draw(const string json)
  {
   ObjectsDeleteAll(0, PFX);
   string plan = Section(json, "plan");
   if(plan != "")
     {
      string ccy = Str(plan, "currency");
      string side = Str(plan, "side");
      double entry = Num(plan, "entry"), stop = Num(plan, "stop"), target = Num(plan, "target");
      double risk = Num(plan, "risk_money", 0), reward = Num(plan, "reward_money", 0), lots = Num(plan, "lots", 0);
      HLine("ENTRY", entry, InpEntryColor, STYLE_SOLID,
            StringFormat("Bot %s %.2f lots @ %s", side == "buy" ? "BUY" : "SELL", lots, DoubleToString(entry, _Digits)));
      HLine("STOP", stop, InpStopColor, STYLE_DASH, StringFormat("Stop: lose %.2f %s", risk, ccy));
      HLine("TARGET", target, InpTargetColor, STYLE_DASH, StringFormat("Target: make %.2f %s", reward, ccy));
      string verdict = Str(plan, "verdict");
      StringToUpper(verdict);
      double p = Num(plan, "p_target");
      string odds = p == EMPTY_VALUE ? "" : StringFormat(" %d%%", (int)MathRound(p * 100));
      color vc = verdict == "GO" ? clrMediumSeaGreen : (verdict == "CAUTION" ? clrGoldenrod : clrTomato);
      Label("Bot: " + verdict + odds, vc);
      g_expires = Str(plan, "expires_utc");
      UpdateAgeLabel();
     }
   else
      g_expires = "";

   string zones = Section(json, "zones");
   int from = 0, idx = 0;
   while(zones != "" && (from = StringFind(zones, "{", from)) >= 0)
     {
      int end = StringFind(zones, "}", from);
      if(end < 0)
         break;
      string z = StringSubstr(zones, from, end - from + 1);
      double lo = Num(z, "from"), hi = Num(z, "to");
      if(lo != EMPTY_VALUE && hi != EMPTY_VALUE)
        {
         string n = PFX + "ZONE_" + IntegerToString(idx++);
         datetime t1 = iTime(_Symbol, _Period, MathMin(200, Bars(_Symbol, _Period) - 1));
         datetime t2 = iTime(_Symbol, _Period, 0) + PeriodSeconds() * 20;
         ObjectCreate(0, n, OBJ_RECTANGLE, 0, t1, lo, t2, hi);
         ObjectSetInteger(0, n, OBJPROP_COLOR, InpZoneColor);
         ObjectSetInteger(0, n, OBJPROP_FILL, true);
         ObjectSetInteger(0, n, OBJPROP_BACK, true);
         ObjectSetInteger(0, n, OBJPROP_SELECTABLE, false);
         ObjectSetString(0, n, OBJPROP_TOOLTIP, Str(z, "kind"));
        }
      from = end + 1;
     }

   string ev = Section(json, "next_event");
   if(ev != "")
     {
      datetime t = UtcToServer(IsoUtc(Str(ev, "time_utc")));
      string n = PFX + "EVENT";
      ObjectCreate(0, n, OBJ_VLINE, 0, t, 0);
      ObjectSetInteger(0, n, OBJPROP_COLOR, InpEventColor);
      ObjectSetInteger(0, n, OBJPROP_STYLE, STYLE_DOT);
      ObjectSetInteger(0, n, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, n, OBJPROP_BACK, true);
      ObjectSetString(0, n, OBJPROP_TOOLTIP, Str(ev, "currency") + " " + Str(ev, "title"));
      ObjectSetString(0, n, OBJPROP_TEXT, Str(ev, "currency") + " " + Str(ev, "title"));
     }
   ChartRedraw();
  }
//+------------------------------------------------------------------+
