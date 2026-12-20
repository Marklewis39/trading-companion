"""Builds headlines.json: 200 labelled headlines for the tagger tests (T08 part C).

Labels: the category and the markets a careful reader would tie the headline to, from the watched list
XAUUSD, EURUSD, GBPUSD, USDJPY, US30, BTCUSD, USOIL. Written by hand in news-wire style, with deliberate variety
(names instead of institutions, numbers, verbs) so the keyword rules are not tested on their own wording.

    python tests/news/fixtures/make_headlines.py
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

USD = ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"]

CB: list[tuple[str, str, list[str]]] = [
    ("Fed holds rates steady at 4.25%-4.50%, signals two cuts this year", "Reuters", USD),
    ("Federal Reserve raises interest rates by 25 basis points", "AP", USD),
    ("FOMC statement: committee leaves federal funds rate unchanged", "Fed", USD),
    ("Powell says the Fed is in no hurry to lower borrowing costs", "Bloomberg", USD),
    ("Fed's Waller backs a December rate cut as labour market cools", "Reuters", USD),
    ("Fed minutes show officials split over pace of easing", "CNBC", USD),
    ("Federal Reserve cuts rates by half a point in surprise move", "WSJ", USD),
    ("Powell testimony: inflation progress 'encouraging but incomplete'", "MarketWatch", USD),
    ("Fed's Williams: monetary policy is well positioned", "Reuters", USD),
    ("Fed officials see higher for longer rates as inflation sticks", "FT", USD),
    ("US central bank keeps policy rate on hold for third meeting", "AFP", USD),
    ("Fed Governor Bowman warns against cutting too soon", "Reuters", USD),
    ("ECB cuts deposit rate to 2.25%, Lagarde keeps door open", "Reuters", ["EURUSD"]),
    ("ECB holds rates, says disinflation is on track", "Bloomberg", ["EURUSD"]),
    ("Lagarde: euro zone inflation to reach target next year", "CNBC", ["EURUSD"]),
    ("ECB raises interest rates for the tenth time in a row", "FT", ["EURUSD"]),
    ("ECB's Schnabel says further rate cuts are not a given", "Reuters", ["EURUSD"]),
    ("ECB policymakers debate pausing easing in March", "Reuters", ["EURUSD"]),
    ("European Central Bank leaves key rates unchanged", "ECB", ["EURUSD"]),
    ("ECB account shows concern over sticky services inflation", "Bloomberg", ["EURUSD"]),
    ("Bank of England holds Bank Rate at 4.0% in 6-3 vote", "BoE", ["GBPUSD"]),
    ("BoE cuts interest rates to 3.75% as inflation eases", "Reuters", ["GBPUSD"]),
    ("Bailey says UK rates will fall gradually", "Sky News", ["GBPUSD"]),
    ("Bank of England raises rates to 5.25%, highest since 2008", "BBC", ["GBPUSD"]),
    ("BoE's Mann warns of persistent wage pressures", "Reuters", ["GBPUSD"]),
    ("Bank of England minutes: MPC split on timing of next cut", "FT", ["GBPUSD"]),
    ("BoJ raises policy rate to 0.75%, highest in three decades", "Nikkei", ["USDJPY"]),
    ("Bank of Japan keeps rates on hold, Ueda hints at hike", "Reuters", ["USDJPY"]),
    ("Ueda: BOJ will keep raising rates if outlook is met", "Bloomberg", ["USDJPY"]),
    ("BoJ ends negative interest rate policy in historic shift", "Kyodo", ["USDJPY"]),
    ("Bank of Japan board member flags yen weakness risks to prices", "Reuters", ["USDJPY"]),
    ("BOJ trims bond purchases, leaves short-term rate unchanged", "Nikkei", ["USDJPY"]),
    ("Fed rate decision: policymakers lower target range to 3.75%-4%", "Reuters", USD),
    ("Fed's Goolsbee says rate path depends on incoming data", "CNBC", USD),
    ("Federal Reserve Board announces discount rate meeting minutes", "Fed", USD),
    ("Powell press conference: tariffs complicate inflation outlook", "Bloomberg", USD),
    ("Fed's Logan opposes further cuts, cites inflation risks", "Reuters", USD),
    ("Fed keeps rates unchanged; dot plot shows fewer cuts", "WSJ", USD),
    ("Treasury yields climb as Fed officials push back on rate cuts", "Reuters", USD),
    ("Fed's Daly: policy is in a good place, no rush to move", "Reuters", USD),
    ("ECB's Lane says inflation outlook supports gradual easing", "Reuters", ["EURUSD"]),
    ("ECB rate decision: deposit facility rate held at 2%", "Reuters", ["EURUSD"]),
    ("ECB's Nagel: rate cuts should not be rushed", "Bloomberg", ["EURUSD"]),
    ("BoE's Pill says rate cuts must be cautious", "Reuters", ["GBPUSD"]),
    ("Bank of England signals pause after surprise inflation jump", "Guardian", ["GBPUSD"]),
    ("BoJ Governor Ueda says yen moves have big effect on prices", "Reuters", ["USDJPY"]),
    ("Fed's Barr: bank capital rules to be revisited", "Reuters", USD),
    ("Powell: Fed will act as appropriate to sustain expansion", "AP", USD),
    ("ECB delivers quarter-point cut, signals more to come", "Reuters", ["EURUSD"]),
    ("Bank of Japan leaves policy steady amid market turbulence", "Reuters", ["USDJPY"]),
]

MACRO: list[tuple[str, str, list[str]]] = [
    ("US CPI rises 0.4% in November, hotter than expected", "Reuters", USD),
    ("US consumer prices increase 3.2% year on year", "AP", USD),
    ("Core CPI jumps to 3.6%, highest in eight months", "Bloomberg", USD),
    ("US inflation cools to 2.7%, lower than expected", "CNBC", USD),
    ("Nonfarm payrolls rise by 256,000, crushing forecasts", "Reuters", USD),
    ("US jobs report: employers add 143,000 jobs, unemployment at 4.0%", "AP", USD),
    ("US unemployment rate unexpectedly rises to 4.3%", "WSJ", USD),
    ("US payrolls miss estimates as hiring slows sharply", "Bloomberg", USD),
    ("US GDP grows 3.1% annualised in third quarter", "Reuters", USD),
    ("US economy contracts 0.3% in first quarter on import surge", "CNBC", USD),
    ("US weekly jobless claims fall to 215,000", "Reuters", USD),
    ("Initial jobless claims jump to highest since 2023", "MarketWatch", USD),
    ("US retail sales climb 0.7% in October", "Reuters", USD),
    ("US retail sales fall unexpectedly as consumers pull back", "Bloomberg", USD),
    ("ISM manufacturing PMI drops to 46.9, contraction deepens", "Reuters", USD),
    ("US services PMI beats forecasts at 54.1", "CNBC", USD),
    ("US PPI rises 0.5%, pointing to sticky inflation", "Reuters", USD),
    ("US core PCE inflation steady at 2.8%", "Reuters", USD),
    ("US consumer confidence slumps to 12-year low", "AP", USD),
    ("US housing starts plunge 9.8% in May", "Reuters", USD),
    ("US durable goods orders surge on aircraft demand", "Reuters", USD),
    ("US trade deficit widens to record $131 billion", "Reuters", USD),
    ("Euro zone inflation rises to 2.4% in November", "Reuters", ["EURUSD"]),
    ("Euro area GDP grows 0.2% in third quarter", "Eurostat", ["EURUSD"]),
    ("German inflation unexpectedly accelerates to 2.6%", "Reuters", ["EURUSD"]),
    ("German manufacturing PMI falls to 42.5, contraction deepens", "Reuters", ["EURUSD"]),
    ("Euro zone unemployment holds at record low 6.3%", "Reuters", ["EURUSD"]),
    ("German Ifo business climate improves in December", "Reuters", ["EURUSD"]),
    ("Euro zone retail sales drop more than expected", "Reuters", ["EURUSD"]),
    ("French inflation slows to 1.3% in October", "Reuters", ["EURUSD"]),
    ("UK inflation jumps to 3.8%, highest in 18 months", "BBC", ["GBPUSD"]),
    ("UK CPI falls to 2.3% as energy prices drop", "Reuters", ["GBPUSD"]),
    ("UK GDP shrinks 0.1% in October", "Reuters", ["GBPUSD"]),
    ("UK unemployment rises to 4.8%, wage growth slows", "Reuters", ["GBPUSD"]),
    ("UK retail sales surge 1.5% in November", "Reuters", ["GBPUSD"]),
    ("UK services PMI beats expectations at 52.8", "Reuters", ["GBPUSD"]),
    ("British wage growth accelerates to 5.9%", "FT", ["GBPUSD"]),
    ("Japan core inflation rises to 3.0%", "Reuters", ["USDJPY"]),
    ("Japan GDP contracts 1.8% annualised in third quarter", "Nikkei", ["USDJPY"]),
    ("Tokyo CPI accelerates, adding pressure for BOJ hike", "Reuters", ["USDJPY"]),
    ("Japan wage growth hits 33-year high", "Kyodo", ["USDJPY"]),
    ("Japan's exports fall for third month", "Reuters", ["USDJPY"]),
    ("US CPI preview: economists expect 0.3% monthly rise", "Reuters", USD),
    ("US JOLTS job openings drop to 7.1 million", "Reuters", USD),
    ("US ADP private payrolls rise 155,000, beating estimates", "CNBC", USD),
    ("US import prices fall 0.3% in October", "Reuters", USD),
    ("Euro zone PMI surprises to upside, services rebound", "Reuters", ["EURUSD"]),
    ("UK inflation unexpectedly cools to 2.0%", "Reuters", ["GBPUSD"]),
    ("US industrial production rises 0.4%", "Reuters", USD),
    ("US Michigan consumer sentiment falls to 51.0", "Reuters", USD),
]

GEO: list[tuple[str, str, list[str]]] = [
    ("Missile strike hits oil facility in the Gulf, crude jumps 6%", "Reuters", ["USOIL", "XAUUSD"]),
    ("Gold surges to record as Middle East conflict escalates", "Bloomberg", ["XAUUSD"]),
    ("Russia launches massive drone attack on Ukraine's energy grid", "AP", ["XAUUSD"]),
    ("US imposes new sanctions on Iranian oil exports", "Reuters", ["USOIL"]),
    ("Ceasefire agreed in Gaza, oil prices slip", "Reuters", ["USOIL"]),
    ("China holds military drills around Taiwan", "Reuters", ["XAUUSD"]),
    ("Trump announces 25% tariffs on Mexican and Canadian imports", "CNBC", ["US30"]),
    ("Israel strikes targets in Iran; gold and oil climb", "Bloomberg", ["XAUUSD", "USOIL"]),
    ("North Korea fires ballistic missile toward Sea of Japan", "Yonhap", ["XAUUSD"]),
    ("Houthi attacks on Red Sea shipping disrupt oil tankers", "Reuters", ["USOIL"]),
    ("EU agrees 16th package of sanctions against Russia", "Reuters", ["EURUSD"]),
    ("Troops mass on border as invasion fears grow", "BBC", ["XAUUSD"]),
    ("US and China agree to pause tariff escalation", "Reuters", ["US30"]),
    ("Peace talks collapse, fighting resumes in eastern Ukraine", "AP", ["XAUUSD"]),
    ("Saudi Arabia and Russia extend oil output cuts, OPEC+ says", "Reuters", ["USOIL"]),
    ("Military coup in West African state; gold miners halt operations", "Reuters", ["XAUUSD"]),
    ("Nuclear talks with Iran stall, oil rises", "Reuters", ["USOIL"]),
    ("Terror attack in European capital rattles markets", "AFP", ["XAUUSD"]),
    ("US Navy blockade of strait raises supply fears", "Reuters", ["USOIL"]),
    ("Tariff war fears send Wall Street sharply lower", "CNBC", ["US30"]),
    ("Ukraine strikes Russian refinery with long-range drones", "Reuters", ["USOIL"]),
    ("Geopolitical tensions push gold above $2,500", "Kitco", ["XAUUSD"]),
    ("Truce holds in Lebanon as talks progress", "Reuters", ["XAUUSD"]),
    ("New US sanctions target Chinese chip makers", "Reuters", ["US30"]),
    ("Airstrikes intensify, safe-haven demand lifts gold", "Reuters", ["XAUUSD"]),
    ("Venezuela tensions escalate, oil climbs 3%", "Reuters", ["USOIL"]),
    ("Military conflict fears weigh on Asian markets", "Reuters", ["XAUUSD"]),
    ("Pakistan and India exchange fire across border", "Reuters", ["XAUUSD"]),
    ("Tariffs on European cars announced by White House", "Reuters", ["EURUSD"]),
    ("Gold slips as ceasefire hopes reduce haven demand", "Reuters", ["XAUUSD"]),
]

CRYPTO: list[tuple[str, str, str, list[str]]] = [
    ("Crypto exchange hacked, $1.4 billion in ether stolen", "crypto_hack", "CoinDesk", ["BTCUSD"]),
    ("DeFi protocol exploit drains $120 million", "crypto_hack", "The Block", ["BTCUSD"]),
    ("Hackers steal $40 million from bitcoin bridge", "crypto_hack", "Decrypt", ["BTCUSD"]),
    ("North Korean hackers behind crypto heist, FBI says", "crypto_hack", "Reuters", ["BTCUSD"]),
    ("Security breach at crypto wallet provider exposes funds", "crypto_hack", "CoinDesk", ["BTCUSD"]),
    ("SEC sues crypto exchange over unregistered securities", "crypto_regulation", "Reuters", ["BTCUSD"]),
    ("Senate passes stablecoin bill, crypto rallies", "crypto_regulation", "Bloomberg", ["BTCUSD"]),
    ("China reiterates ban on crypto trading and mining", "crypto_regulation", "Reuters", ["BTCUSD"]),
    ("EU MiCA rules take full effect for crypto firms", "crypto_regulation", "CoinDesk", ["BTCUSD"]),
    ("SEC drops lawsuit against major crypto exchange", "crypto_regulation", "Reuters", ["BTCUSD"]),
    ("UK regulator grants licence to bitcoin custodian", "crypto_regulation", "FT", ["BTCUSD"]),
    ("Crypto crackdown: South Korea tightens exchange rules", "crypto_regulation", "Reuters", ["BTCUSD"]),
    ("SEC approves spot bitcoin ETFs in landmark decision", "etf", "Bloomberg", ["BTCUSD"]),
    ("Bitcoin ETF inflows hit record $1.2 billion in a day", "etf", "CoinDesk", ["BTCUSD"]),
    ("Spot ether ETF approval expected this week", "etf", "The Block", ["BTCUSD"]),
    ("Bitcoin ETFs see outflows for fifth straight day", "etf", "Bloomberg", ["BTCUSD"]),
    ("SEC rejects Solana ETF application", "etf", "Reuters", ["BTCUSD"]),
    ("Gold ETF holdings rise to highest since 2022", "etf", "WGC", ["XAUUSD"]),
    ("Bitcoin tops $100,000 for the first time", "other", "Reuters", ["BTCUSD"]),
    ("Bitcoin falls 8% as liquidations sweep crypto market", "other", "CoinDesk", ["BTCUSD"]),
    ("Ethereum upgrade goes live on mainnet", "other", "Decrypt", ["BTCUSD"]),
    ("Crypto market cap passes $4 trillion", "other", "Bloomberg", ["BTCUSD"]),
    ("Bitcoin miners sell holdings as hash price drops", "other", "The Block", ["BTCUSD"]),
    ("Tether mints $2 billion USDT in a week", "other", "CoinDesk", ["BTCUSD"]),
    ("Bitcoin whale moves $3 billion to exchange", "other", "Whale Alert", ["BTCUSD"]),
]

COMPANY: list[tuple[str, str, list[str]]] = [
    ("Apple beats earnings estimates on strong iPhone sales", "CNBC", ["US30"]),
    ("Nvidia revenue doubles as AI demand soars", "Reuters", ["US30"]),
    ("Boeing shares fall after delivery delays", "Reuters", ["US30"]),
    ("Microsoft raises full-year guidance", "Bloomberg", ["US30"]),
    ("Tesla quarterly profit misses forecasts", "Reuters", ["US30"]),
    ("Exxon agrees $60 billion acquisition of shale producer", "WSJ", ["USOIL"]),
    ("JPMorgan earnings top expectations on trading boost", "Reuters", ["US30"]),
    ("Disney names new CEO", "Reuters", ["US30"]),
    ("Amazon shares jump after cloud revenue beat", "CNBC", ["US30"]),
    ("Chip maker announces merger with rival", "Reuters", ["US30"]),
    ("Intel cuts 15% of workforce, shares slide", "Reuters", ["US30"]),
    ("Walmart lifts profit outlook", "Reuters", ["US30"]),
    ("Arm IPO prices at top of range", "Bloomberg", ["US30"]),
    ("Goldman Sachs profit rises 20%", "Reuters", ["US30"]),
    ("Shell quarterly profit falls on weaker refining margins", "Reuters", ["USOIL"]),
    ("Meta shares tumble on spending plans", "CNBC", ["US30"]),
    ("Caterpillar earnings beat as infrastructure demand holds", "Reuters", ["US30"]),
    ("UnitedHealth CEO steps down", "Reuters", ["US30"]),
    ("Coca-Cola revenue rises on price increases", "Reuters", ["US30"]),
    ("Barrick Gold quarterly output falls", "Reuters", ["XAUUSD"]),
]

OTHER: list[tuple[str, str, list[str]]] = [
    ("Dow closes at record high as tech rallies", "CNBC", ["US30"]),
    ("Oil prices steady ahead of inventory data", "Reuters", ["USOIL"]),
    ("Gold edges lower as dollar firms", "Reuters", ["XAUUSD"]),
    ("Dollar index climbs to two-month high", "Reuters", USD),
    ("Yen weakens past 155 per dollar", "Reuters", ["USDJPY"]),
    ("Sterling hits one-year high against the dollar", "Reuters", ["GBPUSD"]),
    ("Euro slides to lowest since 2022", "Reuters", ["EURUSD"]),
    ("US crude inventories fall by 4 million barrels", "EIA", ["USOIL"]),
    ("Wall Street ends mixed in thin holiday trade", "AP", ["US30"]),
    ("Silver outperforms gold on industrial demand", "Kitco", ["XAUUSD"]),
    ("Japan's finance minister warns on rapid yen moves", "Reuters", ["USDJPY"]),
    ("Hurricane threatens Gulf of Mexico oil platforms", "Reuters", ["USOIL"]),
    ("US Treasury auction draws weak demand", "Bloomberg", USD),
    ("Dow futures slip ahead of big tech earnings week", "CNBC", ["US30"]),
    ("Gold demand from central banks stays strong, WGC says", "Reuters", ["XAUUSD"]),
    ("Pound falls as UK budget worries mount", "Reuters", ["GBPUSD"]),
    ("Brent crude rebounds after three-day slide", "Reuters", ["USOIL"]),
    ("Euro steadies as traders await data", "Reuters", ["EURUSD"]),
    ("US stocks rally on soft landing hopes", "Reuters", ["US30"]),
    ("Dollar slips as Treasury yields ease", "Reuters", USD),
    ("Asian shares mixed in quiet trading", "AP", []),
    ("Copper hits record on supply worries", "Reuters", []),
    ("Weather forecast: cold snap to lift natural gas demand", "Reuters", []),
    ("Football club agrees record transfer fee", "BBC", []),
    ("New smartphone launch draws long queues", "AP", []),
]


def main() -> None:
    t0 = datetime(2026, 11, 2, 8, 0, tzinfo=UTC)
    rows = []
    groups: list[tuple[str, list[tuple[str, str, list[str]]]]] = [("central_bank", CB), ("macro_data", MACRO),
                                                                   ("geopolitics", GEO), ("company", COMPANY),
                                                                   ("other", OTHER)]  # fmt: skip
    for cat, items in groups:
        for title, src, assets in items:
            rows.append({"title": title, "source": src, "category": cat, "assets": assets})
    for title, cat, src, assets in CRYPTO:
        rows.append({"title": title, "source": src, "category": cat, "assets": assets})
    for i, r in enumerate(rows):
        r["published"] = (t0 + timedelta(minutes=37 * i)).isoformat()
        r["url"] = f"https://news.example/{i}"
    assert len(rows) == 200, len(rows)
    out = Path(__file__).with_name("headlines.json")
    out.write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print(f"{len(rows)} headlines written to {out}")


if __name__ == "__main__":
    main()
