//+------------------------------------------------------------------+
//| CompanionOverlay.mq5                                             |
//| Draws the Trading Companion's plan on your own MT5 chart (T29):  |
//| entry / stop / target lines with money values, S/R zones, the    |
//| next news event and a verdict label. Also shows a text panel     |
//| that explains the chart: market state, trade idea, strategies    |
//| with their test results, and what the bot is doing here. Its     |
//| buttons ask the app to plan a trade and to place that plan.      |
//|                                                                  |
//| An INDICATOR, not an Expert Advisor: it cannot trade itself. The |
//| app places the order, after its risk checks, on demo only.       |
//| No DLLs, no web requests: only files in Common\Files\companion   |
//|   <login>_<chart symbol>.json      the plan, from the app        |
//|   ask_<login>_<symbol>_<tf>.txt    "explain this chart", from us |
//|   panel_<login>_<symbol>_<tf>.txt  the panel's text, from the app|
//|   do_<login>_<symbol>_<tf>.txt     a button press, from us       |
//| All objects start with "CMP_" and are       |
//| removed when the indicator is removed.                           |
//+------------------------------------------------------------------+
#property copyright   "Trading Companion (personal use)"
#property version     "3.01"
#property description "Explains this chart and plans trades with the companion app. The app places them, on a demo account only."
#property indicator_chart_window
#property indicator_plots 0

input int   InpPollSeconds = 1;              // Check for a new plan every N seconds
input color InpEntryColor  = clrDodgerBlue;  // Entry line
input color InpStopColor   = clrTomato;      // Stop-loss line
input color InpTargetColor = clrMediumSeaGreen; // Target line
input color InpZoneColor   = C'60,70,100';   // Support / resistance zones
input color InpEventColor  = clrGoldenrod;   // Next news event
input bool  InpPanel       = true;           // Show the panel that explains this chart
input double InpCapital    = 1000;           // Trade plan: money for this trade
input double InpProfit     = 20;             // Trade plan: profit wanted
input int   InpPanelX      = 8;              // Panel: distance from the left
input int   InpPanelY      = 90;             // Panel: distance from the top
input int   InpPanelFont   = 9;              // Panel: text size

#define PFX "CMP_"
#define PNL "CMPP_"   // panel objects: kept when the plan is redrawn
#define STALE 45      // seconds without news from the app before the panel says so
#define CONFIRM 5000  // milliseconds to press "Place trade" a second time

string   g_file = "";
string   g_ask = "", g_panel = "", g_do = "", g_shown = "";
string   g_plan = "";        // id of the plan on the panel; "-" when it can't be placed; "" without a plan
string   g_sure = "";        // the plan whose "Place trade" was pressed once
uint     g_sureAt = 0;
bool     g_open = true;
int      g_page = 0;         // part of the text on show when the chart is too short for all of it
uint     g_asked = 0;
datetime g_lastModified = 0;
long     g_lastSize = -1;

//+------------------------------------------------------------------+
int OnInit()
  {
   g_file = StringFormat("companion\\%I64d_%s.json", AccountInfoInteger(ACCOUNT_LOGIN), SafeName(_Symbol));
   string chart = StringFormat("%I64d_%s_%s.txt", AccountInfoInteger(ACCOUNT_LOGIN), SafeName(_Symbol), TfName());
   g_ask = "companion\\ask_" + chart;
   g_panel = "companion\\panel_" + chart;
   g_do = "companion\\do_" + chart;
   g_plan = "";
   g_sure = "";
   g_shown = "";
   g_asked = 0;
   EventSetTimer(MathMax(1, InpPollSeconds));
   if(InpPanel)
      Panel();
   Refresh(true);
   return(INIT_SUCCEEDED);
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
   if(InpPanel)
     {
      FileDelete(g_ask, FILE_COMMON);   // the app stops reading this chart
      FileDelete(g_do, FILE_COMMON);
     }
   ObjectsDeleteAll(0, PNL);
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
   if(InpPanel)
      Panel();
  }

void OnChartEvent(const int id, const long &lparam, const double &dparam, const string &sparam)
  {
   if(id != CHARTEVENT_OBJECT_CLICK || StringFind(sparam, PNL + "B") != 0 || sparam == PNL + "BACK")
      return;
   string what = StringSubstr(sparam, StringLen(PNL));
   if(what == "BMORE")
      g_page++;
   else
      g_page = 0;
   if(what == "BUTTON")
      g_open = !g_open;
   else
      if(what == "BPLACE" && g_sure != g_plan)
        {
         g_sure = g_plan;            // the second press within 5 seconds sends it
         g_sureAt = GetTickCount();
        }
      else
        {
         if(what == "BPLACE")
            Press("place");
         if(what == "BAUTO")
            Press("auto");
         if(what == "BBUY")
            Press("buy");
         if(what == "BSELL")
            Press("sell");
         if(what == "BCLOSE")
            Press("close");
         if(what != "BMORE")
            g_sure = "";
        }
   g_shown = "";
   Panel();
  }

//+------------------------------------------------------------------+
//| Buttons: a small file tells the app what was pressed             |
//+------------------------------------------------------------------+
void Press(const string what)
  {
   int h = FileOpen(g_do, FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON, 0, CP_UTF8);
   if(h == INVALID_HANDLE)
      return;
   FileWriteString(h, what + "|" + (what == "place" ? g_plan : "") + "|" + DoubleToString(InpCapital, 2) + "|" + DoubleToString(InpProfit, 2));
   FileClose(h);
  }

void Button(const string name, int x, int y, int w, const string text, color back)
  {
   string b = PNL + name;
   ObjectCreate(0, b, OBJ_BUTTON, 0, 0, 0);
   ObjectSetInteger(0, b, OBJPROP_XDISTANCE, x);
   ObjectSetInteger(0, b, OBJPROP_YDISTANCE, y);
   ObjectSetInteger(0, b, OBJPROP_XSIZE, w);
   ObjectSetInteger(0, b, OBJPROP_YSIZE, 20);
   ObjectSetInteger(0, b, OBJPROP_FONTSIZE, 8);
   ObjectSetInteger(0, b, OBJPROP_BGCOLOR, back);
   ObjectSetInteger(0, b, OBJPROP_COLOR, clrWhite);
   ObjectSetString(0, b, OBJPROP_TEXT, text);
   ObjectSetInteger(0, b, OBJPROP_STATE, false);
   ObjectSetInteger(0, b, OBJPROP_SELECTABLE, false);
  }

//+------------------------------------------------------------------+
//| The panel that explains this chart                               |
//+------------------------------------------------------------------+
string TfName()
  {
   return(StringSubstr(EnumToString(_Period), 7));   // PERIOD_M15 -> M15
  }

void Ask()
  {
   if(g_asked != 0 && GetTickCount() - g_asked < 5000)
      return;
   int h = FileOpen(g_ask, FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON | FILE_SHARE_READ, 0, CP_UTF8);
   if(h == INVALID_HANDLE)
      return;
   FileWriteString(h, _Symbol + "|" + TfName());
   FileClose(h);
   g_asked = GetTickCount();
  }

void Panel()
  {
   if(g_open)
      Ask();
   string rows[], plan = "";
   long at = 0;
   if(FileIsExist(g_panel, FILE_COMMON))
     {
      int h = FileOpen(g_panel, FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON | FILE_SHARE_READ | FILE_SHARE_WRITE, 0, CP_UTF8);
      if(h == INVALID_HANDLE)
         return;                     // being replaced right now: try again next second
      if(!FileIsEnding(h))
         at = StringToInteger(FileReadString(h));
      while(!FileIsEnding(h))
        {
         string row = FileReadString(h);
         if(StringFind(row, "p|") == 0)
            plan = StringSubstr(row, 2);
         else
            if(StringFind(row, "|") > 0)
           {
            int n = ArraySize(rows);
            ArrayResize(rows, n + 1);
            rows[n] = row;
           }
        }
      FileClose(h);
     }
   bool live = (long)TimeGMT() - at <= STALE && ArraySize(rows) > 0;
   g_plan = live ? plan : "";
   if(g_sure != "" && (g_sure != g_plan || GetTickCount() - g_sureAt > CONFIRM))
      g_sure = "";
   if(!live)
     {
      ArrayResize(rows, 2);
      rows[0] = "w|Waiting for the Trading Companion app.";
      rows[1] = "m|Open the app if it is closed. It answers within a minute.";
     }
   double px = InpPanelFont * TerminalInfoInteger(TERMINAL_SCREEN_DPI) / 72.0;   // text size in pixels on this screen
   int step = MathMax(InpPanelFont * 2, (int)(px * 1.35));
   int width = MathMax(InpPanelFont * 42, (int)(px * 33));
   int top = 28 + (live ? 26 : 0) + (g_plan != "" ? 26 : 0);   // below the rows of buttons
   int total = ArraySize(rows), high = (int)ChartGetInteger(0, CHART_HEIGHT_IN_PIXELS, 0);
   int panelY = InpPanelY;
   if(panelY + top + 6 + step * total > high)
      panelY = MathMin(InpPanelY, 22);   // short chart: start just under its title
   int fit = MathMin(total, MathMax(1, (high - panelY - top - 6) / step));
   int pages = (total + fit - 1) / fit;
   g_page %= pages;
   int first = g_page * fit, shown = MathMin(fit, total - first);
   string all = StringFormat("%d/%d/%d/", panelY, fit, g_page) + (g_open ? (live ? "live" : "") + g_plan + "/" + g_sure : "closed");
   for(int i = 0; g_open && i < ArraySize(rows); i++)
      all += rows[i] + "\n";
   if(all == g_shown)
      return;
   g_shown = all;
   ObjectsDeleteAll(0, PNL);
   if(g_open)
     {
      string back = PNL + "BACK";
      ObjectCreate(0, back, OBJ_RECTANGLE_LABEL, 0, 0, 0);
      ObjectSetInteger(0, back, OBJPROP_XDISTANCE, InpPanelX);
      ObjectSetInteger(0, back, OBJPROP_YDISTANCE, panelY);
      ObjectSetInteger(0, back, OBJPROP_XSIZE, width);
      ObjectSetInteger(0, back, OBJPROP_YSIZE, top + 6 + step * shown);
      ObjectSetInteger(0, back, OBJPROP_BGCOLOR, C'22,27,38');
      ObjectSetInteger(0, back, OBJPROP_BORDER_TYPE, BORDER_FLAT);
      ObjectSetInteger(0, back, OBJPROP_COLOR, C'60,70,100');
      ObjectSetInteger(0, back, OBJPROP_SELECTABLE, false);
      for(int i = first; i < first + shown; i++)
        {
         string tone = StringSubstr(rows[i], 0, 1);
         color c = tone == "h" ? C'120,170,255' : (tone == "g" ? clrMediumSeaGreen : (tone == "w" ? clrGoldenrod :
                   (tone == "m" ? C'140,148,165' : C'225,229,238')));
         string n = PNL + "L" + IntegerToString(i);
         ObjectCreate(0, n, OBJ_LABEL, 0, 0, 0);
         ObjectSetInteger(0, n, OBJPROP_XDISTANCE, InpPanelX + 10);
         ObjectSetInteger(0, n, OBJPROP_YDISTANCE, panelY + top + step * (i - first));
         ObjectSetInteger(0, n, OBJPROP_FONTSIZE, InpPanelFont);
         ObjectSetString(0, n, OBJPROP_FONT, tone == "h" ? "Segoe UI Semibold" : "Segoe UI");
         ObjectSetInteger(0, n, OBJPROP_COLOR, c);
         ObjectSetString(0, n, OBJPROP_TEXT, StringSubstr(rows[i], 2));
         ObjectSetInteger(0, n, OBJPROP_SELECTABLE, false);
        }
     }
   int x = InpPanelX + 4, y = panelY + 4;
   Button("BUTTON", x, y, 190, g_open ? "Trading Companion: hide" : "Trading Companion: show", C'45,55,80');
   if(g_open && pages > 1)
      Button("BMORE", x + 194, y, width - 202, StringFormat("More (%d of %d)", g_page + 1, pages), C'45,55,80');
   if(g_open && live)
     {
      int w = (width - 16) / 3;
      Button("BAUTO", x, y + 26, w, "Best strategy", C'40,80,140');
      Button("BBUY", x + w + 4, y + 26, w, "Plan a buy", C'45,55,80');
      Button("BSELL", x + 2 * (w + 4), y + 26, w, "Plan a sell", C'45,55,80');
      if(g_plan != "")
         Button("BCLOSE", x, y + 52, w, "Close plan", C'45,55,80');
      if(g_plan != "" && g_plan != "-")
         Button("BPLACE", x + w + 4, y + 52, 2 * w + 4, g_sure == g_plan ? "Press again to place it" : "Place this trade",
                g_sure == g_plan ? C'170,60,40' : C'35,110,70');
     }
   ChartRedraw();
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
