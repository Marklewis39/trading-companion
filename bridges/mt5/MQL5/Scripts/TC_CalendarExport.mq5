//+------------------------------------------------------------------+
//| TC_CalendarExport.mq5 — Trading Companion                         |
//| Exports MT5's built-in economic calendar to a tab-separated file  |
//| in the shared Common\Files folder, where the app reads it.        |
//| Read-only: this script never trades.                              |
//|                                                                   |
//| Values are written RAW (x1,000,000; LONG_MIN = missing) and times |
//| in trade-server time; the app converts both.                      |
//+------------------------------------------------------------------+
#property copyright "Trading Companion"
#property version   "1.30"
#property script_show_inputs
#property strict

input int      InpDaysBack  = 120;             // Days back (quick refresh)
input datetime InpFrom      = 0;               // Or a start date for history, e.g. 2017.05.01 (slow first time)
input int      InpDaysAhead = 14;              // Days ahead of now
input string   InpFile      = "tc_calendar.csv";

// One calendar request per month: a single 2017-to-now request times out (error 5401) while MT5 is
// still downloading its calendar database. Every month has events, so an EMPTY answer also means "not
// downloaded yet": both are retried with growing pauses.
int FetchMonth(datetime from, datetime to, MqlCalendarValue &out[])
  {
   for(int attempt = 0; attempt < 8 && !IsStopped(); attempt++)
     {
      ResetLastError();
      int n = CalendarValueHistory(out, from, to);
      int err = GetLastError();
      if(n > 0 && err == 0)
         return n;
      if(err != 5401 && err != 0)   // only timeouts and empty answers are worth retrying
        {
         PrintFormat("TC_CalendarExport: %s - %s failed (error %d)", TimeToString(from, TIME_DATE), TimeToString(to, TIME_DATE), err);
         return -1;
        }
      Sleep(1500 * (attempt + 1));
     }
   return -1;
  }

datetime MonthStart(datetime t)
  {
   MqlDateTime d;
   TimeToStruct(t, d);
   d.day = 1; d.hour = 0; d.min = 0; d.sec = 0;
   return StructToTime(d);
  }

datetime PrevMonth(datetime month_start)
  {
   MqlDateTime d;
   TimeToStruct(month_start, d);
   d.mon -= 1;
   if(d.mon < 1) { d.mon = 12; d.year -= 1; }
   return StructToTime(d);
  }

void OnStart()
  {
   datetime to = TimeTradeServer() + InpDaysAhead * 86400;
   datetime from = InpFrom > 0 ? InpFrom : TimeTradeServer() - InpDaysBack * 86400;
   string tmp = InpFile + ".tmp";
   int h = FileOpen(tmp, FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON, 0, CP_UTF8);
   if(h == INVALID_HANDLE)
     {
      PrintFormat("TC_CalendarExport: cannot open %s (error %d)", tmp, GetLastError());
      return;
     }
   FileWriteString(h, "value_id\tevent_id\ttime_server\tperiod\trevision\tactual\tforecast\tprevious\t"
                      "revised_previous\timpact_type\tcountry_code\tcurrency\tevent_name\timportance\tunit\t"
                      "multiplier\tdigits\texported_server\texported_gmt\n");

   ulong  cached_event = 0;
   MqlCalendarEvent ev;
   MqlCalendarCountry country;
   long exported_server = (long)TimeTradeServer();
   long exported_gmt    = (long)TimeGMT();
   int written = 0, failed_months = 0;

   // newest first: upcoming and recent events (what the risk filter needs) are written even if older
   // months time out
   datetime end = to;
   datetime start = MonthStart(to);
   while(end > from && !IsStopped())
     {
      if(start < from)
         start = from;
      Comment(StringFormat("TC_CalendarExport: reading %s ... %d events so far", TimeToString(start, TIME_DATE), written));
      MqlCalendarValue values[];
      int n = FetchMonth(start, end, values);
      if(n < 0)
         failed_months++;
      for(int i = 0; i < n; i++)
        {
         if(values[i].time >= end)   // the end of the range is inclusive: avoid writing it twice
            continue;
         if(values[i].event_id != cached_event)
           {
            if(!CalendarEventById(values[i].event_id, ev))
               continue;
            if(!CalendarCountryById(ev.country_id, country))
               continue;
            cached_event = values[i].event_id;
           }
         string name = ev.name;
         StringReplace(name, "\t", " ");
         StringReplace(name, "\n", " ");
         string line = StringFormat("%I64u\t%I64u\t%I64d\t%I64d\t%d\t%I64d\t%I64d\t%I64d\t%I64d\t%d\t%s\t%s\t%s\t%d\t%d\t%d\t%d\t%I64d\t%I64d\n",
                                    values[i].id, values[i].event_id, (long)values[i].time, (long)values[i].period,
                                    values[i].revision, values[i].actual_value, values[i].forecast_value,
                                    values[i].prev_value, values[i].revised_prev_value, (int)values[i].impact_type,
                                    country.code, country.currency, name, (int)ev.importance, (int)ev.unit,
                                    (int)ev.multiplier, (int)ev.digits, exported_server, exported_gmt);
         FileWriteString(h, line);
         written++;
        }
      end = start;
      start = PrevMonth(start);
     }
   FileClose(h);
   Comment("");

   if(IsStopped())
     {
      FileDelete(tmp, FILE_COMMON);
      Print("TC_CalendarExport: stopped before the end - the previous export was kept.");
      return;
     }
   if(written == 0)
     {
      FileDelete(tmp, FILE_COMMON);
      Print("TC_CalendarExport: no calendar values. Is the terminal connected? Try again in a minute.");
      return;
     }
   // replace the old export in one step so the app never reads a half-written file
   FileDelete(InpFile, FILE_COMMON);
   if(!FileMove(tmp, FILE_COMMON, InpFile, FILE_COMMON | FILE_REWRITE))
      PrintFormat("TC_CalendarExport: could not rename %s (error %d)", tmp, GetLastError());
   PrintFormat("TC_CalendarExport: wrote %d events to Common\\Files\\%s%s", written, InpFile,
               failed_months > 0 ? StringFormat(" (%d months failed - run again to fill them)", failed_months) : "");
  }
//+------------------------------------------------------------------+
