//+------------------------------------------------------------------+
//| TradeBridge.mq4 - lets the Trading Companion app use MetaTrader 4 |
//|                                                                   |
//| It only carries questions and answers between the app and this    |
//| terminal, as small files in MetaTrader's shared folder. It makes  |
//| no decisions, uses no DLL, opens no network connection and cannot |
//| move money. The other side is core/app/connectors/mt4/bridge.py.  |
//+------------------------------------------------------------------+
#property copyright "Trading Companion"
#property version   "1.00"
#property strict

#define PROTOCOL 1
#define RETRIES  3

input bool InpAllowTrading = true;   // false: the app can look, but never trade

int    g_login = -1;
string g_dir   = "";
uint   g_beat  = 0;
string g_last  = "";

//+------------------------------------------------------------------+
int OnInit()
  {
   if(!EventSetMillisecondTimer(100))
      return(INIT_FAILED);
   SetFolder();
   Comment("TradeBridge: connected to the Trading Companion app");
   return(INIT_SUCCEEDED);
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
   FileDelete(g_dir+"state.json",FILE_COMMON);
   Comment("");
  }

void OnTimer()
  {
   if(AccountNumber()!=g_login)
      SetFolder();
   WriteState();
   ReadRequests();
  }

//+------------------------------------------------------------------+
//| One folder per account. Questions left from before are dropped:   |
//| an old order must never be carried out later.                     |
//+------------------------------------------------------------------+
void SetFolder()
  {
   if(g_login>=0)
      FileDelete(g_dir+"state.json",FILE_COMMON);
   g_login=AccountNumber();
   g_dir="TradingCompanion\\mt4\\"+IntegerToString(g_login)+"\\";
   FolderCreate("TradingCompanion",FILE_COMMON);
   FolderCreate("TradingCompanion\\mt4",FILE_COMMON);
   FolderCreate("TradingCompanion\\mt4\\"+IntegerToString(g_login),FILE_COMMON);
   DropFiles("req_*");
   DropFiles("res_*");
   g_last="";
  }

void DropFiles(string mask)
  {
   string name;
   long h=FileFindFirst(g_dir+mask,name,FILE_COMMON);
   if(h==INVALID_HANDLE)
      return;
   do
      FileDelete(g_dir+name,FILE_COMMON);
   while(FileFindNext(h,name));
   FileFindClose(h);
  }

//+------------------------------------------------------------------+
//| JSON                                                              |
//+------------------------------------------------------------------+
string Txt(string s)
  {
   StringReplace(s,"\\","/");
   StringReplace(s,"\"","'");
   StringReplace(s,"\r"," ");
   StringReplace(s,"\n"," ");
   StringReplace(s,"\t"," ");
   return("\""+s+"\"");
  }

string Num(double v,int digits=8)
  {
   if(!MathIsValidNumber(v))
      v=0;
   return(DoubleToString(v,digits));
  }

string Int(long v)    { return(IntegerToString(v)); }
string Bool(bool v)   { return(v ? "true" : "false"); }
string Pair(string key,string value) { return("\""+key+"\":"+value); }

// The app sends one flat object with text values only: {"cmd":"OPEN","lots":"0.1",...}
string Arg(string json,string key)
  {
   string mark="\""+key+"\":\"";
   int a=StringFind(json,mark);
   if(a<0)
      return("");
   a+=StringLen(mark);
   int b=StringFind(json,"\"",a);
   return(b<0 ? "" : StringSubstr(json,a,b-a));
  }

double ArgNum(string json,string key) { return(StringToDouble(Arg(json,key))); }
long   ArgInt(string json,string key) { return(StringToInteger(Arg(json,key))); }

// Written under another name first, so the app never reads half a file.
bool Save(string name,string text)
  {
   string part=g_dir+name+".part";
   int h=FileOpen(part,FILE_WRITE|FILE_TXT|FILE_ANSI|FILE_COMMON,0,CP_UTF8);
   if(h==INVALID_HANDLE)
      return(false);
   FileWriteString(h,text);
   FileClose(h);
   for(int i=0; i<20; i++)      // another program, such as a virus scanner, may hold it for a moment
     {
      if(FileMove(part,FILE_COMMON,g_dir+name,FILE_COMMON|FILE_REWRITE))
         return(true);
      Sleep(10);
     }
   return(false);
  }

//+------------------------------------------------------------------+
//| Heartbeat, account and prices                                     |
//+------------------------------------------------------------------+
void WriteState()
  {
   string prices="";
   int total=MathMin(SymbolsTotal(true),200);   // beyond that the app asks for one price at a time
   for(int i=0; i<total; i++)
     {
      string s=SymbolName(i,true);
      double bid=MarketInfo(s,MODE_BID),ask=MarketInfo(s,MODE_ASK);
      if(bid<=0 || ask<=0)
         continue;
      int d=(int)MarketInfo(s,MODE_DIGITS);
      prices+=(prices=="" ? "" : ",")+Pair(s,"["+Int((long)MarketInfo(s,MODE_TIME))+","+Num(bid,d)+","+Num(ask,d)+"]");
     }
   if(prices==g_last && GetTickCount()-g_beat<500)
      return;
   string text="{"+Pair("protocol",Int(PROTOCOL))+","+Pair("utc",Int((long)TimeGMT()))+","+
               Pair("login",Int(AccountNumber()))+","+Pair("server",Txt(AccountServer()))+","+
               Pair("currency",Txt(AccountCurrency()))+","+Pair("leverage",Int(AccountLeverage()))+","+
               Pair("trade_mode",Int(AccountInfoInteger(ACCOUNT_TRADE_MODE)))+","+
               Pair("balance",Num(AccountBalance(),2))+","+Pair("equity",Num(AccountEquity(),2))+","+
               Pair("margin",Num(AccountMargin(),2))+","+
               Pair("connected",Bool(IsConnected()))+","+Pair("algo",Bool(MayTrade()))+","+
               Pair("account_trade",Bool(AccountInfoInteger(ACCOUNT_TRADE_ALLOWED)!=0))+","+
               Pair("account_expert",Bool(AccountInfoInteger(ACCOUNT_TRADE_EXPERT)!=0))+","+
               Pair("prices","{"+prices+"}")+"}";
   if(Save("state.json",text))
     {
      g_last=prices;
      g_beat=GetTickCount();
     }
  }

bool MayTrade()
  {
   return(InpAllowTrading && TerminalInfoInteger(TERMINAL_TRADE_ALLOWED)!=0 && MQLInfoInteger(MQL_TRADE_ALLOWED)!=0);
  }

//+------------------------------------------------------------------+
//| Questions                                                         |
//+------------------------------------------------------------------+
void ReadRequests()
  {
   string name;
   for(int n=0; n<10; n++)      // at most ten in a row, then the heartbeat comes first again
     {
      long f=FileFindFirst(g_dir+"req_*.json",name,FILE_COMMON);
      if(f==INVALID_HANDLE)
         return;
      FileFindClose(f);
      string json="";
      int h=FileOpen(g_dir+name,FILE_READ|FILE_TXT|FILE_ANSI|FILE_COMMON,0,CP_UTF8);
      if(h==INVALID_HANDLE)
         return;
      while(!FileIsEnding(h))
         json+=FileReadString(h);
      FileClose(h);
      // Removed before it is carried out. If that fails, another chart has taken it: never do it twice.
      if(!FileDelete(g_dir+name,FILE_COMMON))
         return;
      string id=StringSubstr(name,4,StringLen(name)-9);
      int code=0;
      string message="",data="null";
      if((long)TimeGMT()>ArgInt(json,"until"))
        {
         code=128;
         message="too late";
        }
      else
         code=Answer(json,message,data);
      if(code!=0 && message=="")
         message="error "+Int(code);
      Save("res_"+id+".json","{"+Pair("ok",Bool(code==0))+","+Pair("code",Int(code))+","+Pair("message",Txt(message))+","+
           Pair("server_time",Int((long)TimeCurrent()))+","+Pair("data",data)+"}");
     }
  }

int Answer(string json,string &message,string &data)
  {
   string cmd=Arg(json,"cmd");
   ResetLastError();
   if(cmd=="PING" || cmd=="HELLO")
     {
      data="{"+Pair("protocol",Int(PROTOCOL))+"}";
      return(0);
     }
   if(cmd=="SYMBOLS") return(Symbols(Arg(json,"symbol"),data));
   if(cmd=="QUOTE")   return(OneQuote(Arg(json,"symbol"),data));
   if(cmd=="BARS")    return(Candles(json,data));
   if(cmd=="ORDERS")  return(Orders(data));
   if(cmd=="HISTORY") return(History(ArgInt(json,"from"),data));
   if(cmd=="CHECK")   return(Check(json,message));
   if(cmd=="OPEN" || cmd=="MODIFY" || cmd=="CLOSE" || cmd=="DELETE")
     {
      if(!MayTrade())
        {
         message="AutoTrading is off";
         return(4109);
        }
      for(int i=0; i<30 && IsTradeContextBusy(); i++)
         Sleep(100);
      if(cmd=="OPEN")   return(OpenOrder(json,data));
      if(cmd=="MODIFY") return(Modify(json));
      if(cmd=="CLOSE")  return(CloseOrder(json,data));
      return(OrderDelete((int)ArgInt(json,"ticket")) ? 0 : Failed());
     }
   message="unknown question";
   return(1000);
  }

int Failed()
  {
   int e=GetLastError();
   return(e==0 ? 2 : e);
  }

//+------------------------------------------------------------------+
//| Markets                                                           |
//+------------------------------------------------------------------+
string OneSymbol(string s)
  {
   return("{"+Pair("name",Txt(s))+","+Pair("path",Txt(SymbolInfoString(s,SYMBOL_PATH)))+","+
          Pair("base",Txt(SymbolInfoString(s,SYMBOL_CURRENCY_BASE)))+","+
          Pair("profit",Txt(SymbolInfoString(s,SYMBOL_CURRENCY_PROFIT)))+","+
          Pair("calc",Int((long)MarketInfo(s,MODE_PROFITCALCMODE)))+","+
          Pair("digits",Int((long)MarketInfo(s,MODE_DIGITS)))+","+Pair("point",Num(MarketInfo(s,MODE_POINT)))+","+
          Pair("tick_size",Num(MarketInfo(s,MODE_TICKSIZE)))+","+Pair("tick_value",Num(MarketInfo(s,MODE_TICKVALUE)))+","+
          Pair("contract",Num(MarketInfo(s,MODE_LOTSIZE),4))+","+Pair("lot_min",Num(MarketInfo(s,MODE_MINLOT),4))+","+
          Pair("lot_max",Num(MarketInfo(s,MODE_MAXLOT),4))+","+Pair("lot_step",Num(MarketInfo(s,MODE_LOTSTEP),4))+","+
          Pair("stops",Int((long)MarketInfo(s,MODE_STOPLEVEL)))+","+Pair("freeze",Int((long)MarketInfo(s,MODE_FREEZELEVEL)))+","+Pair("margin",Num(MarketInfo(s,MODE_MARGINREQUIRED),4))+","+
          Pair("trade_mode",Int(SymbolInfoInteger(s,SYMBOL_TRADE_MODE)))+","+
          Pair("swap_type",Int((long)MarketInfo(s,MODE_SWAPTYPE)))+","+Pair("swap_long",Num(MarketInfo(s,MODE_SWAPLONG),4))+","+
          Pair("swap_short",Num(MarketInfo(s,MODE_SWAPSHORT),4))+","+
          Pair("swap_day",Int(SymbolInfoInteger(s,SYMBOL_SWAP_ROLLOVER3DAYS)))+"}");
  }

int Symbols(string one,string &data)
  {
   if(one!="")
     {
      if(!SymbolSelect(one,true))
         return(4106);
      data="["+OneSymbol(one)+"]";
      return(0);
     }
   string out="";
   for(int i=0; i<SymbolsTotal(true); i++)
      out+=(i==0 ? "" : ",")+OneSymbol(SymbolName(i,true));
   data="["+out+"]";
   return(0);
  }

int OneQuote(string s,string &data)
  {
   if(!SymbolSelect(s,true))
      return(4106);
   int d=(int)MarketInfo(s,MODE_DIGITS);
   data="["+Int((long)MarketInfo(s,MODE_TIME))+","+Num(MarketInfo(s,MODE_BID),d)+","+Num(MarketInfo(s,MODE_ASK),d)+"]";
   return(0);
  }

int Candles(string json,string &data)
  {
   string s=Arg(json,"symbol");
   ENUM_TIMEFRAMES period=(ENUM_TIMEFRAMES)ArgInt(json,"period");
   if(!SymbolSelect(s,true))
      return(4106);
   MqlRates r[];
   int n;
   if(Arg(json,"count")!="")
      n=CopyRates(s,period,(int)ArgInt(json,"pos"),(int)ArgInt(json,"count"),r);
   else
      n=CopyRates(s,period,(datetime)ArgInt(json,"from"),(datetime)ArgInt(json,"to"),r);
   int e=GetLastError();
   if(e==4066 || (n<0 && e==4073))   // being downloaded from the broker: the app asks again
      return(4066);
   int d=(int)MarketInfo(s,MODE_DIGITS);
   string out="";
   for(int i=0; i<n; i++)
      out+=(i==0 ? "[" : ",[")+Int((long)r[i].time)+","+Num(r[i].open,d)+","+Num(r[i].high,d)+","+Num(r[i].low,d)+","+
           Num(r[i].close,d)+","+Int(r[i].tick_volume)+"]";
   data="["+out+"]";
   return(0);
  }

//+------------------------------------------------------------------+
//| Orders. MetaTrader 4 calls open trades and waiting orders both    |
//| "orders"; type 0 and 1 are open trades, 2 to 5 wait for a price.  |
//+------------------------------------------------------------------+
string OneOrder(bool closed)
  {
   int d=(int)MarketInfo(OrderSymbol(),MODE_DIGITS);
   if(d<=0)
      d=8;
   return("{"+Pair("ticket",Int(OrderTicket()))+","+Pair("symbol",Txt(OrderSymbol()))+","+Pair("type",Int(OrderType()))+","+
          Pair("lots",Num(OrderLots(),4))+","+Pair("price",Num(OrderOpenPrice(),d))+","+
          Pair("time",Int((long)OrderOpenTime()))+","+Pair("sl",Num(OrderStopLoss(),d))+","+
          Pair("tp",Num(OrderTakeProfit(),d))+","+Pair("close",Num(OrderClosePrice(),d))+","+
          Pair("closed",Int(closed ? (long)OrderCloseTime() : 0))+","+Pair("expires",Int((long)OrderExpiration()))+","+
          Pair("profit",Num(OrderProfit(),2))+","+Pair("swap",Num(OrderSwap(),2))+","+
          Pair("commission",Num(OrderCommission(),2))+","+Pair("magic",Int(OrderMagicNumber()))+","+
          Pair("comment",Txt(OrderComment()))+"}");
  }

int Orders(string &data)
  {
   string out="";
   for(int i=0; i<OrdersTotal(); i++)
      if(OrderSelect(i,SELECT_BY_POS,MODE_TRADES))
         out+=(out=="" ? "" : ",")+OneOrder(false);
   data="["+out+"]";
   return(0);
  }

int History(long from,string &data)
  {
   string out="";
   for(int i=0; i<OrdersHistoryTotal(); i++)
      if(OrderSelect(i,SELECT_BY_POS,MODE_HISTORY) && (long)OrderCloseTime()>=from)
         out+=(out=="" ? "" : ",")+OneOrder(true);
   data="["+out+"]";
   return(0);
  }

//+------------------------------------------------------------------+
//| Trading                                                           |
//+------------------------------------------------------------------+
int Check(string json,string &message)
  {
   double left=AccountFreeMarginCheck(Arg(json,"symbol"),(int)ArgInt(json,"type"),ArgNum(json,"lots"));
   int e=GetLastError();
   if(left<=0 || e==134)
     {
      message="not enough money";
      return(134);
     }
   return(0);
  }

// These answers mean that nothing was done, so asking once more is safe.
bool MayRetry(int e)
  {
   return(e==129 || e==135 || e==136 || e==138 || e==146);
  }

// Every order of the app has its own number: find it if it already exists.
int FindByMagic(int magic)
  {
   int i;
   for(i=OrdersTotal()-1; i>=0; i--)
      if(OrderSelect(i,SELECT_BY_POS,MODE_TRADES) && OrderMagicNumber()==magic)
         return(OrderTicket());
   for(i=OrdersHistoryTotal()-1; i>=0; i--)
      if(OrderSelect(i,SELECT_BY_POS,MODE_HISTORY) && OrderMagicNumber()==magic)
         return(OrderTicket());
   return(0);
  }

int OpenOrder(string json,string &data)
  {
   string s=Arg(json,"symbol");
   int type=(int)ArgInt(json,"type"),magic=(int)ArgInt(json,"magic");
   int d=(int)MarketInfo(s,MODE_DIGITS);
   if(magic==0 || type<OP_BUY || type>OP_SELLSTOP)
      return(3);
   int ticket=FindByMagic(magic);
   int e=0;
   for(int i=0; ticket<=0 && i<RETRIES; i++)
     {
      double price=ArgNum(json,"price");
      if(type==OP_BUY)
         price=MarketInfo(s,MODE_ASK);
      if(type==OP_SELL)
         price=MarketInfo(s,MODE_BID);
      ResetLastError();
      ticket=OrderSend(s,type,ArgNum(json,"lots"),NormalizeDouble(price,d),(int)ArgInt(json,"slippage"),
                       NormalizeDouble(ArgNum(json,"sl"),d),NormalizeDouble(ArgNum(json,"tp"),d),
                       Arg(json,"comment"),magic,(datetime)ArgInt(json,"expires"),clrNONE);
      if(ticket>0)
         break;
      e=Failed();
      if(!MayRetry(e))
         break;
      Sleep(300);
      RefreshRates();
     }
   if(ticket<=0)
      return(e);
   double filled=OrderSelect(ticket,SELECT_BY_TICKET) ? OrderOpenPrice() : 0;
   data="{"+Pair("ticket",Int(ticket))+","+Pair("price",Num(filled,d))+"}";
   return(0);
  }

int Modify(string json)
  {
   int ticket=(int)ArgInt(json,"ticket");
   if(!OrderSelect(ticket,SELECT_BY_TICKET) || OrderCloseTime()!=0)
      return(4108);
   int d=(int)MarketInfo(OrderSymbol(),MODE_DIGITS);
   bool waiting=OrderType()>OP_SELL;
   double price=waiting && ArgNum(json,"price")>0 ? ArgNum(json,"price") : OrderOpenPrice();
   datetime expires=waiting ? (datetime)ArgInt(json,"expires") : 0;
   return(OrderModify(ticket,NormalizeDouble(price,d),NormalizeDouble(ArgNum(json,"sl"),d),
                      NormalizeDouble(ArgNum(json,"tp"),d),expires,clrNONE) ? 0 : Failed());
  }

int CloseOrder(string json,string &data)
  {
   int ticket=(int)ArgInt(json,"ticket"),e=0;
   for(int i=0; i<RETRIES; i++)
     {
      if(!OrderSelect(ticket,SELECT_BY_TICKET) || OrderCloseTime()!=0)
         return(4108);
      string s=OrderSymbol();
      int d=(int)MarketInfo(s,MODE_DIGITS);
      double price=MarketInfo(s,OrderType()==OP_BUY ? MODE_BID : MODE_ASK);
      ResetLastError();
      if(OrderClose(ticket,MathMin(ArgNum(json,"lots"),OrderLots()),NormalizeDouble(price,d),(int)ArgInt(json,"slippage"),clrNONE))
        {
         if(OrderSelect(ticket,SELECT_BY_TICKET))
            price=OrderClosePrice();
         data="{"+Pair("ticket",Int(ticket))+","+Pair("price",Num(price,d))+"}";
         return(0);
        }
      e=Failed();
      if(!MayRetry(e))
         break;
      Sleep(300);
      RefreshRates();
     }
   return(e);
  }
//+------------------------------------------------------------------+
