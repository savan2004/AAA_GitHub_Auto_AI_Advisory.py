/* Real DOM-level click-through regression for the public free MSK website.
   Uses jsdom; stubs only canvas pixels and browser print/download APIs. */
const {JSDOM}=require("jsdom");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const {test}=require("node:test");
const root=path.join(__dirname,"..");
function build(){
 const html=fs.readFileSync(path.join(root,"index.html"),"utf8");
 const dom=new JSDOM(html,{url:"https://msk-web-advisory-preview.onrender.com/",runScripts:"outside-only",pretendToBeVisual:true});
 const w=dom.window;
 const drawing={setTransform(){},fillRect(){},beginPath(){},moveTo(){},lineTo(){},stroke(){},fillText(){},setLineDash(){}};
 w.HTMLCanvasElement.prototype.getContext=function(){return drawing};
 w.HTMLCanvasElement.prototype.getBoundingClientRect=function(){return {left:0,top:0,width:920,height:390}};
 Object.defineProperty(w.HTMLCanvasElement.prototype,"clientWidth",{get(){return 920}});
 Object.defineProperty(w.HTMLCanvasElement.prototype,"clientHeight",{get(){return 390}});
 w.print=()=>{};
 w.alert=(msg)=>{throw Error("Unexpected browser alert: "+msg)};
 w.URL.createObjectURL=()=> "blob:https://test/abc";
 w.URL.revokeObjectURL=()=>{};
 // Deterministic offline-provider default; individual live-feed tests override.
 w.fetch=async()=>({ok:false,status:503});
 for(const f of ["config.js","app.js","features.js","market_widget.js","dashboard.js","import_center.js","report.js","portfolio_audit.js","dashboard_evidence.js"]){
   w.eval(fs.readFileSync(path.join(root,f),"utf8"));
 }
 return w;
}
function clickTab(w,tab){const el=w.document.querySelector('[data-tab="'+tab+'"]');assert.ok(el,"missing button "+tab);el.click();return w.document.getElementById("detailBody");}
test("website defaults to real BEL EOD request, with no invented quote before load",()=>{
 const w=build();assert.match(w.document.getElementById("dataLabel").textContent,/NSE:BEL/);
 assert.equal(w.document.getElementById("ticker").value,"BEL");
 assert.equal(w.document.getElementById("lastPrice").textContent,"No MSK quote");
 assert.match(w.document.getElementById("backendIndicator").textContent,/Checking research API|offline|Neon API/);
 assert.ok(w.MSKWeb.features);w.close();
});
test("all menu buttons respond after ten-stock synthetic demo",()=>{
 const w=build();w.document.getElementById("loadSample").click();
 const F=w.MSKWeb.features;
 assert.equal(F.library.size,10);
 assert.equal(w.document.getElementById("symbolCount").textContent,"10 SYMBOLS");
 assert.match(w.document.getElementById("dataLabel").textContent,/SYNTHETIC/);
 assert.match(w.document.getElementById("lastPrice").textContent,/₹/);
 assert.ok(Number(w.document.getElementById("chartCanvas").width)>0);
 for(const label of ["overview","technical","fundamental","chart","screener","breadth","pdf","ai"]){
    const panel=clickTab(w,label);
    assert.ok(panel.textContent.length>25,"empty tab "+label);
 }
 let pane=clickTab(w,"breadth");
 assert.match(pane.textContent,/Advances/);
 assert.match(pane.textContent,/Declines/);
 assert.match(pane.textContent,/Coverage/);
 pane=clickTab(w,"screener");
 assert.equal(pane.querySelectorAll("tbody tr").length,10);
 const sel=pane.querySelector("#trendFilter");
 sel.value="Uptrend";sel.dispatchEvent(new w.Event("change",{bubbles:true}));
 assert.ok(pane.querySelectorAll("tbody tr").length<=10);
 pane=clickTab(w,"pdf");
 assert.match(pane.textContent,/Print/);
 assert.equal(w.document.getElementById("ticker").value,"DEMO01");
 assert.equal(F.choose("DEMO03",false),true);
 assert.equal(w.document.getElementById("ticker").value,"DEMO03");
 assert.match(w.document.getElementById("chartTitle").textContent,/DEMO03/);
 assert.equal(F.choose("BEL",false),true);
 assert.equal(F.getExternalSymbol(),"BEL");
 assert.match(w.document.getElementById("dataLabel").textContent,/NSE:BEL/);
 assert.equal(w.document.getElementById("lastPrice").textContent,"No MSK quote");
 assert.equal(w.document.getElementById("signal").textContent,"NOT ASSESSED");
 assert.equal(w.document.body.classList.contains("market-external"),true);
 assert.equal(w.document.getElementById("chartCanvas").hidden,true);
 assert.equal(w.document.querySelector("#externalNseChart tv-advanced-chart"),null);
 assert.equal(w.document.querySelector("#externalNseChart script"),null);
 assert.match(w.document.querySelector("#externalNseChart").textContent,/SOURCE NOT AVAILABLE|DATA ACCESS RESTRICTED/);
 assert.match(w.document.querySelector("#externalNseChart").textContent,/NSE:BEL/);
 assert.doesNotMatch(w.document.getElementById("analysisLines").textContent,/DEMO03/);
 w.document.getElementById("loadSample").click();
 assert.equal(F.getExternalSymbol(),null);
 assert.equal(w.document.getElementById("chartCanvas").hidden,false);
 assert.equal(w.document.getElementById("ticker").value,"DEMO01");
 assert.equal(w.document.getElementById("externalNseChart"),null);
 w.close();
});
test("financial statement button consumes source-dated values and does not invent ratios",()=>{
 const w=build();const F=w.MSKWeb.features;
 w.document.getElementById("loadSample").click();
 clickTab(w,"fundamental");
 assert.match(w.document.getElementById("detailBody").textContent,/No financial statements imported/);
 F.importFundamentals("symbol,asof,source,pe,roe_percent,revenue_growth_percent,market_cap_inr,debt_equity_ratio\nDEMO01,2026-09-30,User-uploaded filing,21.2,11.3,7.5,3000000000000,0.48");
 const pane=clickTab(w,"fundamental");
 assert.match(pane.textContent,/21.20/);
 assert.match(pane.textContent,/User-uploaded filing/);
 assert.match(pane.textContent,/2026-09-30/);
 assert.match(F.offlineAnswer("Explain ROE and valuation"),/21.20|ROE/);
 w.close();
});
test("real CSV import supports many symbols, user symbols and legitimate price candles",()=>{
 const w=build();const F=w.MSKWeb.features;const lines=["symbol,timestamp,open,high,low,close,volume"];
 for(const name of ["ABC","XYZ"]){for(let i=0;i<80;i++){
  const d=new Date(Date.UTC(2026,0,1+i)).toISOString().slice(0,10);
  const base=name==="ABC"?100:250,c=base+i*.5;
  lines.push(name+","+d+","+(c-1)+","+(c+3)+","+(c-3)+","+c+","+(15000+i));
 }}
 F.importBars(lines.join("\n"),"user-candles.csv");
 assert.equal(F.library.size,2);
 assert.equal(F.choose("XYZ",false),true);
 assert.match(w.document.getElementById("chartTitle").textContent,/XYZ/);
 let pan=clickTab(w,"breadth");assert.match(pan.textContent,/2 uploaded/);
 assert.match(w.document.getElementById("dataLabel").textContent,/USER CSV|UNVERIFIED/);
 w.close();
});
test("ask AI never fakes generative replies; answers are local and research-bound",()=>{
 const w=build();
 w.document.getElementById("loadSample").click();
 clickTab(w,"ai");
 const input=w.document.getElementById("chatInput");
 input.value="Explain market trend and volume";w.document.getElementById("chatForm").dispatchEvent(new w.Event("submit",{cancelable:true,bubbles:true}));
 const txt=w.document.getElementById("chatHistory").textContent;
 assert.match(txt,/LOCAL RULE-BASED RESEARCH/);
 assert.match(txt,/SIMULATED|SYNTHETIC/);
 assert.match(txt,/NOT GENERATIVE AI/);
 assert.doesNotMatch(txt,/Sure shot buy|Guaranteed/);
 w.close();
});

test("BEL search button and research tabs refuse restricted embed without demo prices",()=>{
 const w=build(),doc=w.document;
 const input=doc.getElementById("ticker");
 input.value="BEL";doc.getElementById("analyzeSymbol").click();
 assert.equal(w.MSKWeb.features.getExternalSymbol(),"BEL");
 assert.match(doc.getElementById("chartTitle").textContent,/NSE:BEL/);
 assert.equal(doc.body.classList.contains("market-external"),true);
 assert.equal(doc.getElementById("signal").textContent,"NOT ASSESSED");
 assert.equal(doc.getElementById("lastPrice").textContent,"No MSK quote");
 assert.equal(doc.getElementById("adx").textContent,"—");
 assert.equal(doc.getElementById("vol").textContent,"—");
 assert.match(doc.getElementById("dataLabel").textContent,/Historical data fetch failed safely|no imported MSK market data/);
 assert.ok(doc.querySelector("#externalNseChart a[href='https://in.tradingview.com/symbols/NSE-BEL/']"));
 for(const name of ["overview","technical","fundamental","chart","screener","breadth","pdf","ai"]){
   const detail=clickTab(w,name);
   assert.match(detail.textContent,/NSE:BEL|TradingView|unavailable|Unavailable|third-party|data|OHLCV|MSK research PDF|financial-statement CSV|Financial Statements|Upload one or more symbols|Breadth requires|No stock data loaded/,name);
   assert.doesNotMatch(detail.textContent,/DEMO01.*₹/,name);
 }
 assert.equal(doc.querySelector("#externalFundamentals"),null,
  "No unverified legacy financial widget");
 clickTab(w,"technical");
 assert.equal(doc.querySelector("#externalTechnicalRating"),null);
 assert.match(doc.getElementById("detailBody").textContent,/cannot display this NSE symbol/);
 clickTab(w,"fundamental");
 assert.match(doc.getElementById("detailBody").textContent,/Import Financial Statements \(CSV\)/);
 assert.equal(doc.querySelector("#externalFundamentals"),null);
 assert.match(w.MSKWeb.features.offlineAnswer("Analyze BEL with buy target"),/no licensed OHLCV or filings/);
 input.value="INVALID$TICKER";doc.getElementById("analyzeSymbol").click();
 assert.equal(w.MSKWeb.features.getExternalSymbol(),"BEL","invalid text must not select arbitrary untrusted symbols");
 w.close();
});
test("Real CSV import replaces external BEL viewer and restores accurate indicators",()=>{
 const w=build(),f=w.MSKWeb.features;
 f.choose("BEL",false);assert.equal(f.getExternalSymbol(),"BEL");
 const lines=["symbol,timestamp,open,high,low,close,volume"];
 for(let i=0;i<66;i++){const d=new Date(Date.UTC(2026,0,i+1)).toISOString().slice(0,10),p=150+i*.25;
   lines.push(["BEL",d,p,p+2,p-2,p+1,12000+i].join(","));
 }
 f.importBars(lines.join("\n"),"BEL-unverified-history.csv");
 assert.equal(f.getExternalSymbol(),null);
 assert.equal(w.document.getElementById("chartCanvas").hidden,false);
 assert.equal(w.document.getElementById("externalNseChart"),null);
 assert.equal(w.document.body.classList.contains("market-external"),false);
 assert.match(w.document.getElementById("chartTitle").textContent,/BEL/);
 assert.match(w.document.getElementById("priceMeta").textContent,/user CSV/);
 assert.notEqual(w.document.getElementById("adx").textContent,"—");
 w.close();
});

test("restricted NSE symbols show honest stock-specific source links, never default Apple widgets",()=>{
 const w=build(),doc=w.document,F=w.MSKWeb.features;
 F.choose("BEL",false);
 let widget=doc.querySelector("tv-advanced-chart");
 assert.equal(widget,null);
 assert.equal(doc.querySelector(".nse-unavailable")?.getAttribute("data-symbol"),"NSE:BEL");
 assert.equal(doc.querySelector("script[src*='embed-widget-advanced-chart.js']"),null);
 assert.equal(doc.querySelector("script[src*='embed-widget-financials.js']"),null);
 assert.ok(doc.body.classList.contains("market-external"));
 assert.ok(doc.getElementById("explain").hidden);
 F.choose("INFY",false);
 widget=doc.querySelector("tv-advanced-chart");
 assert.equal(widget,null);
 assert.equal(doc.querySelector(".nse-unavailable")?.getAttribute("data-symbol"),"NSE:INFY");
 assert.equal(doc.querySelectorAll("tv-advanced-chart").length,0);
 assert.doesNotMatch(doc.getElementById("dataLabel").textContent,/NSE:BEL/);
 const panel=clickTab(w,"technical");
 assert.equal(panel.querySelector("tv-technical-analysis"),null);
 assert.equal(doc.querySelector(".nse-unavailable")?.getAttribute("data-symbol"),"NSE:INFY");
 w.document.getElementById("loadSample").click(); // Demo must be opted in again; external NSE clears synthetic list.
 assert.equal(F.getExternalSymbol(),null);
 F.choose("DEMO02",false);
 assert.equal(doc.querySelector("tv-advanced-chart"),null);
 assert.equal(doc.body.classList.contains("market-external"),false);
 assert.equal(doc.getElementById("explain").hidden,false);
 w.close();
});

test("BEL TejHQ EOD response creates real historical candles and never mixes demo rows",async()=>{
 const w=build(),f=w.MSKWeb.features;
 const bars=[];
 for(let i=119;i>=0;i--){
   const date=new Date(Date.now()-(i+1)*86400000).toISOString().slice(0,10);
   const v=350+(120-i)*.12;
   bars.push({date,open:v,high:v+2,low:v-2,close:v+.4,volume:700000+i*200});
 }
 let requested="";
 w.fetch=async(url)=>{
   requested=String(url);
   return {ok:true,json:async()=>({meta:{symbol:"BEL",exchange:"NSE",count:bars.length},data:bars})};
 };
 f.choose("BEL",false);
 await new Promise(resolve=>setTimeout(resolve,100));
 assert.match(requested,/api\.tejhq\.dev\/v1\/ohlcv\/nse\/BEL/);
 assert.equal(f.getExternalSymbol(),null);
 assert.equal(f.library.size,1,"Synthetic DEMO stocks must never mix with actual EOD");
 assert.equal(f.library.get("BEL").source,"tej_eod");
 assert.equal(w.document.getElementById("dataLabel").getAttribute("data-eod-provider"),"TejHQ");
 assert.equal(w.document.getElementById("dataLabel").getAttribute("data-market-asof"),bars.at(-1).date);
 assert.match(w.document.getElementById("dataLabel").textContent,/NSE END-OF-DAY.*NOT INTRADAY\/LIVE/);
 assert.equal(w.document.body.classList.contains("market-eod"),true);
 assert.equal(w.document.getElementById("chartCanvas").hidden,false);
 assert.equal(w.document.getElementById("externalNseChart"),null);
 assert.match(w.document.getElementById("lastPrice").textContent,/₹/);
 assert.match(w.document.getElementById("priceMeta").textContent,/NSE EOD.*not live/);
 assert.equal(w.document.getElementById("signal").textContent,"RESEARCH ONLY");
 assert.match(w.document.getElementById("adx").textContent,/\d/);
 assert.match(w.document.getElementById("vol").textContent,/x/);
 assert.match(f.offlineAnswer("Analyze BEL trend and volume"),/TejHQ.*NSE historical EOD/);
 w.close();
});
test("Wrong provider symbol cannot overwrite BEL with AAPL candles",async()=>{
 const w=build(),f=w.MSKWeb.features;
 w.fetch=async()=>({ok:true,json:async()=>({meta:{symbol:"AAPL",exchange:"NASDAQ"},data:[]})});
 f.choose("BEL",false);
 await new Promise(resolve=>setTimeout(resolve,50));
 assert.equal(f.getExternalSymbol(),"BEL");
 assert.equal(w.document.getElementById("lastPrice").textContent,"No MSK quote");
 assert.match(w.document.getElementById("dataLabel").textContent,/Provider symbol\/exchange mismatch/);
 assert.equal(w.document.body.classList.contains("market-eod"),false);
 assert.equal(w.document.querySelector("tv-advanced-chart"),null);
 w.close();
});
test("Stale NSE EOD provider history must fail closed",async()=>{
 const w=build(),f=w.MSKWeb.features;
 const bars=[];
 for(let i=0;i<75;i++){
   const date=new Date(Date.UTC(2020,0,1+i)).toISOString().slice(0,10);
   bars.push({date,open:100,high:103,low:97,close:101,volume:180000});
 }
 w.fetch=async()=>({ok:true,json:async()=>({meta:{symbol:"BEL",exchange:"NSE"},data:bars})});
 f.choose("BEL",false);
 await new Promise(resolve=>setTimeout(resolve,50));
 assert.equal(f.getExternalSymbol(),"BEL");
 assert.equal(w.document.getElementById("lastPrice").textContent,"No MSK quote");
 assert.match(w.document.getElementById("dataLabel").textContent,/stale or future dated/);
 w.close();
});

test("professional dashboard displays and routes ALL eight real research actions",()=>{
 const w=build(),d=w.document;
 assert.match(d.querySelector("h1").textContent,/Research Dashboard/);
 assert.equal(d.querySelectorAll(".nav[data-tab]").length,9);
 assert.equal(d.querySelectorAll(".action-card[data-go]").length,9);
 assert.equal(d.querySelectorAll(".watch-stock[data-stock]").length,4);
 assert.ok(d.getElementById("researchDetail"));
 assert.ok(d.getElementById("aiPanel"));
 assert.ok(d.querySelector('link[href="dashboard.css"]'));
 assert.ok(w.MSKDashboard);
 d.getElementById("loadSample").click();
 for(const tab of ["technical","fundamental","screener","pdf","chart","breadth","ai","portfolio","overview"]){
   const action=d.querySelector('.action-card[data-go="'+tab+'"]');
   action.click();
   assert.equal(w.MSKDashboard.activeTab(),tab);
   assert.equal(d.querySelector(".nav.active").dataset.tab,tab);
   assert.ok(d.getElementById("detailBody").textContent.length>12,"Inert module: "+tab);
 }
 d.querySelector('.watch-stock[data-stock="RELIANCE"]').click();
 assert.equal(d.getElementById("ticker").value,"RELIANCE");
 assert.match(d.getElementById("dataLabel").textContent,/NSE:RELIANCE/);
 assert.equal(d.getElementById("lastPrice").textContent,"No MSK quote");
 d.getElementById("mobileMenuToggle").click();
 assert.equal(d.body.classList.contains("menu-open"),true);
 assert.equal(d.getElementById("mobileMenuToggle").getAttribute("aria-expanded"),"true");
 d.getElementById("mobileScrim").click();
 assert.equal(d.body.classList.contains("menu-open"),false);
 w.close();
});
test("EOD source badge updates and stock watchlist actually loads issuer-specific provider",async()=>{
 const w=build(),d=w.document;
 const stock="TCS";
 const bars=[];for(let i=119;i>=0;i--){
   const date=new Date(Date.now()-(i+1)*86400000).toISOString().slice(0,10),p=3000+i/5;
   bars.push({date,open:p,high:p+5,low:p-5,close:p+1,volume:10000+i*20});
 }
 w.fetch=async()=>({ok:true,json:async()=>({meta:{symbol:stock,exchange:"NSE"},data:bars})});
 d.querySelector('.watch-stock[data-stock="TCS"]').click();
 await new Promise(resolve=>setTimeout(resolve,110));
 assert.equal(d.getElementById("ticker").value,"TCS");
 assert.equal(w.MSKWeb.state.kind,"tej_eod");
 assert.equal(w.MSKWeb.features.library.size,1);
 assert.equal(d.getElementById("lastPrice").textContent.startsWith("₹"),true);
 assert.equal(d.getElementById("signal").textContent,"RESEARCH ONLY");
 assert.match(d.getElementById("feedTrustLabel").textContent,/HISTORICAL NSE EOD/);
 assert.equal(d.querySelector('.watch-stock[data-stock="TCS"]').classList.contains("selected"),true);
 w.close();
});

test("Import Center is discoverable, has 3 modes, and preview validates CSV and reports failure",async()=>{
 const w=build(),d=w.document,F=w.MSKWeb.features;
 assert.ok(d.getElementById("openImport"));
 d.getElementById("openImport").click();
 assert.equal(d.getElementById("importModal").hidden,false);
 assert.equal(d.querySelectorAll("[data-import-kind]").length,3);
 assert.equal(d.getElementById("confirmImport").disabled,true);
 w.MSKImport.readPreview("symbol,timestamp,open,high,low,close,volume\nAUDIT,2026-01-01,10,12,9,11,100");
 assert.match(d.getElementById("importRows").textContent,/AUDIT/);
 d.querySelector('[data-import-kind="fundamental"]').click();
 assert.match(d.getElementById("importKindTitle").textContent,/Financial/);
 d.querySelector('[data-import-kind="portfolio"]').click();
 assert.match(d.getElementById("importKindTitle").textContent,/Portfolio|holdings/);
 assert.throws(()=>w.MSKImport.readPreview("symbol,quantity\nAAA,5"),/Missing columns/);
 d.getElementById("closeImport").click();
 assert.equal(d.getElementById("importModal").hidden,true);
 w.close();
});
test("Private portfolio importer rejects wrong rows and does not invent prices",()=>{
 const w=build(),D=w.MSKImport;
 assert.throws(()=>D.holdings("symbol,quantity,buy_price\nBEL,-1,150"),/Invalid holdings/);
 const x=D.holdings("symbol,quantity,buy_price\nBEL,10,100\nTCS,4,3000");
 assert.equal(x.count,2);assert.equal(x.matched,0);
 assert.equal(w.MSKPortfolio.rows[0].estimated_value,null);
 assert.equal(w.MSKPortfolio.rows[0].source,"none");
 w.close();
});
test("Ask Research 3-month question discloses non-forecastable target and correct TejHQ source",async()=>{
 const w=build(),F=w.MSKWeb.features,bars=[];
 for(let i=119;i>=0;i--){
  const date=new Date(Date.now()-(i+1)*86400000).toISOString().slice(0,10);
  const p=800+i*.4;
  bars.push({date,open:p,high:p+2,low:p-2,close:p+1,volume:10000+i});
 }
 w.fetch=async()=>({ok:true,json:async()=>({meta:{symbol:"SBIN",exchange:"NSE"},data:bars})});
 F.choose("SBIN",false);
 await new Promise(r=>setTimeout(r,120));
 const a=F.offlineAnswer("SBIN Upper Target for 3 month");
 assert.match(a,/NOT available|not available/i);
 assert.match(a,/TejHQ.*NSE historical EOD/);
 assert.match(a,/RESEARCH ONLY/);
 assert.doesNotMatch(a,/USER-UPLOADED CSV|guaranteed target/);
 w.close();
});

test("Portfolio tab is real, source-labelled and does not invent P&L",()=>{
 const w=build(),d=w.document;
 w.MSKImport.holdings("symbol,quantity,buy_price\nBEL,10,100\nRELIANCE,2,800");
 w.MSKDashboard.go("portfolio",{scroll:false});
 assert.equal(w.MSKDashboard.activeTab(),"portfolio");
 assert.match(d.getElementById("detailBody").textContent,/Holdings 2/);
 assert.match(d.getElementById("detailBody").textContent,/Not calculated|No aggregate P&L/);
 assert.match(d.querySelector(".heading-block h1").textContent,/Portfolio Health/);
 assert.equal(w.location.hash,"#portfolio");
 w.close();
});

test("technical button displays historic support resistance EMA ADX and pattern without invented values",()=>{
 const w=build(),d=w.document;
 d.getElementById("loadSample").click();
 d.querySelector('[data-tab="technical"]').click();
 const body=d.getElementById("detailBody").textContent;
 for(const term of ["Historical support","Historical resistance","EMA 20","EMA 50","ADX (14)","Relative volume","Pattern finder","RESEARCH ONLY"]){
   assert.ok(body.includes(term),"missing technical observation: "+term);
 }
 assert.match(body,/FICTIONAL DEMO/);
 w.MSKWeb.features.choose("BEL",false);
 d.querySelector('[data-tab="technical"]').click();
 assert.match(d.getElementById("detailBody").textContent,/No validated price history|no historical OHLCV/i);
 assert.match(d.getElementById("detailBody").textContent,/Import dated OHLCV CSV/);
 assert.doesNotMatch(d.getElementById("detailBody").textContent,/Historical support.*₹/);
 w.close();
});

test("CSV import button rejects unterminated quoted fields before enabling Import",()=>{
 const w=build(),d=w.document;
 d.getElementById("openImport").click();
 assert.equal(d.getElementById("importModal").hidden,false);
 assert.throws(
  ()=>w.MSKImport.readPreview('symbol,timestamp,open,high,low,close,volume\n"BEL,2026-01-01,10,12,9,11,100'),
  /unclosed quoted field/i
 );
 assert.equal(d.getElementById("confirmImport").disabled,true);
 d.getElementById("closeImport").click();
 assert.equal(d.getElementById("importModal").hidden,true);
 w.close();
});

test("Research Report generates exactly eight source-aware pages without fabricated fundamentals",()=>{
 const w=build(),d=w.document;
 d.getElementById("loadSample").click();
 d.querySelector('[data-tab="pdf"]').click();
 const pages=d.querySelectorAll("#mskReportDocument .msk-report-page");
 assert.equal(pages.length,8);
 for(let i=0;i<8;i++)assert.equal(pages[i].dataset.page,String(i+1));
 assert.match(pages[0].textContent,/Company overview/);
 assert.match(pages[2].textContent,/P\/E|ROE/);
 assert.match(pages[4].textContent,/prior-session highs/);
 assert.match(pages[5].textContent,/Sector and peer/);
 assert.match(pages[7].textContent,/RESEARCH ONLY/);
 assert.match(pages[1].textContent,/Unavailable/);
 assert.doesNotMatch(pages[7].textContent,/Guaranteed return|BUY NOW/);
 let printed=false;
 w.print=()=>{printed=true;assert.ok(d.body.classList.contains("msk-report-printing"));};
 d.querySelector(".msk-report-actions button").click();
 assert.equal(printed,true);
 w.close();
});
test("Research Report refuses to reuse stock financials when data provider is unavailable",()=>{
 const w=build(),d=w.document;
 w.MSKWeb.features.choose("BEL",false);
 d.querySelector('[data-tab="pdf"]').click();
 const report=d.getElementById("mskReportDocument");
 assert.equal(report.querySelectorAll(".msk-report-page").length,8);
 assert.match(report.textContent,/No historical market source|No dated financial source/);
 assert.doesNotMatch(report.textContent,/SYNTHETIC TEST DATA/);
 w.close();
});


/* Nine independent acceptance cases. These exercise observable DOM outcomes;
   a visible clickable button alone is NOT sufficient acceptance. */
test("AC01 Dashboard: stock search and evidence status are visible",()=>{
 const w=build(),d=w.document;
 d.getElementById("loadSample").click();
 w.MSKDashboard.go("overview",{scroll:false});
 assert.equal(w.MSKDashboard.activeTab(),"overview");
 assert.ok(d.getElementById("ticker").value.startsWith("DEMO"));
 assert.match(d.getElementById("dataLabel").textContent,/SYNTHETIC/);
 w.close();
});
test("AC02 Technical: support/resistance and EMA/ADX appear from dated bars",()=>{
 const w=build(),d=w.document;
 d.getElementById("loadSample").click();
 w.MSKDashboard.go("technical",{scroll:false});
 const content=d.getElementById("detailBody").textContent;
 for(const term of ["Historical support","Historical resistance","EMA 20","EMA 50","ADX (14)","Pattern finder"])
   assert.ok(content.includes(term),"Missing computed technical value: "+term);
 assert.match(content,/FICTIONAL DEMO|RESEARCH ONLY/);
 w.close();
});
test("AC03 Fundamentals: company-specific imported ratios, not placeholder-only view",()=>{
 const w=build(),d=w.document;
 d.getElementById("loadSample").click();
 const sym=d.getElementById("ticker").value;
 w.MSKWeb.features.importFundamentals(
  "symbol,asof,source,pe,roe_percent,revenue_growth_percent,market_cap_inr,debt_equity_ratio\n"+
  sym+",2026-09-30,Demo annual filing,22,16,8,55000000000,0.33");
 w.MSKDashboard.go("fundamental",{scroll:false});
 const body=d.getElementById("detailBody").textContent;
 assert.match(body,/Return on equity|P\/E/);
 assert.match(body,/Demo annual filing/);
 assert.match(body,/22/);
 w.close();
});
test("AC04 Chart: canvas is drawn when OHLCV data are loaded",()=>{
 const w=build(),d=w.document;
 d.getElementById("loadSample").click();
 w.MSKDashboard.go("chart",{scroll:false});
 assert.ok(d.getElementById("chartCanvas").width>0);
 assert.equal(d.getElementById("chartCanvas").hidden,false);
 assert.match(d.getElementById("chartTitle").textContent,/Historical daily candlesticks/);
 w.close();
});
test("AC05 Screener: ten loaded symbols and filter controls are present",()=>{
 const w=build(),d=w.document;
 d.getElementById("loadSample").click();
 w.MSKDashboard.go("screener",{scroll:false});
 const body=d.getElementById("detailBody");
 assert.equal(body.querySelectorAll("tbody tr").length,10);
 assert.ok(body.querySelector("#trendFilter"));
 assert.ok(body.querySelector("#minADX"));
 w.close();
});
test("AC06 Breadth: computed breadth explicitly declares limited coverage",()=>{
 const w=build(),d=w.document;
 d.getElementById("loadSample").click();
 w.MSKDashboard.go("breadth",{scroll:false});
 const body=d.getElementById("detailBody").textContent;
 assert.match(body,/Advances/);
 assert.match(body,/Declines/);
 assert.match(body,/Coverage/);
 assert.match(body,/SYNTHETIC|DEMO|test|uploaded/i);
 w.close();
});
test("AC07 Report: eight actual sections are created for the selected symbol",()=>{
 const w=build(),d=w.document;
 d.getElementById("loadSample").click();
 w.MSKDashboard.go("pdf",{scroll:false});
 const pages=d.querySelectorAll("#mskReportDocument .msk-report-page");
 assert.equal(pages.length,8);
 assert.match(pages[0].textContent,/Company overview/);
 assert.match(pages[7].textContent,/RESEARCH ONLY/);
 w.close();
});
test("AC08 AI: answer remains local and does not pretend to be generative AI",()=>{
 const w=build(),d=w.document;
 d.getElementById("loadSample").click();
 w.MSKDashboard.go("ai",{scroll:false});
 const box=d.getElementById("chatInput");
 box.value="What is ADX?";
 d.getElementById("chatForm").dispatchEvent(new w.Event("submit",{bubbles:true,cancelable:true}));
 assert.match(d.getElementById("chatHistory").textContent,/ADX/);
 assert.match(d.getElementById("chatHistory").textContent,/NOT GENERATIVE AI/);
 w.close();
});
test("AC09 Portfolio: imported holdings produce table without invented P&L",()=>{
 const w=build(),d=w.document;
 w.MSKImport.holdings("symbol,quantity,buy_price\nBEL,2,100\nTCS,3,150");
 w.MSKDashboard.go("portfolio",{scroll:false});
 const body=d.getElementById("detailBody").textContent;
 assert.match(body,/Holdings 2/);
 assert.match(body,/No aggregate P&L/);
 assert.equal(d.getElementById("detailBody").querySelectorAll("tbody tr").length,2);
 w.close();
});


test("Portfolio audit buttons provide three imports plus explicit run and exports",async()=>{
 const w=build(),d=w.document,F=w.MSKWeb.features;
 w.MSKImport.holdings("symbol,quantity,buy_price\nAAA,2,100\nBBB,3,200");
 const date=new Date(Date.now()-86400000).toISOString().slice(0,10);
 for(const symbol of ["AAA","BBB"]){
   const bars=Array.from({length:55},(_,i)=>({
      date:new Date(Date.now()-(55-i)*86400000).toISOString().slice(0,10),
      open:150+i,high:152+i,low:149+i,close:151+i,volume:5000+i
   }));
   bars[bars.length-1].date=date;
   F.library.set(symbol,{bars,source:"tej_eod",file:"Test dated EOD",asof:date});
 }
 w.MSKDashboard.go("portfolio",{scroll:false});
 let panel=d.getElementById("detailBody");
 assert.match(panel.textContent,/Upload|Replace Holdings CSV/);
 for(const v of ["Import Historical Prices CSV","Import Financial Ratios CSV","Run Portfolio Audit"])
   assert.ok([...panel.querySelectorAll("button")].some(b=>b.textContent.includes(v)),v);
 const run=[...panel.querySelectorAll("button")].find(b=>b.textContent==="Run Portfolio Audit");
 run.click();
 await new Promise(r=>setTimeout(r,120));
 const result=w.MSKPortfolioAudit.getAudit();
 assert.ok(result);
 assert.equal(result.priced,2);
 assert.equal(result.commonDate,date);
 assert.equal(result.totalValue,2*205+3*205);
 assert.equal(result.totalGain,result.totalValue-800);
 panel=d.getElementById("detailBody");
 assert.match(panel.textContent,/Historical unrealized gain/);
 assert.ok([...panel.querySelectorAll("button")].some(b=>b.textContent==="Download Audit CSV"));
 assert.ok([...panel.querySelectorAll("button")].some(b=>b.textContent.includes("Save Audit PDF")));
 w.close();
});
test("Portfolio audit refuses aggregate P&L with missing or mixed EOD data",()=>{
 const w=build();
 const h=[{symbol:"AAA",quantity:2,buy_price:100},{symbol:"BBB",quantity:1,buy_price:150}];
 const first=w.MSKPortfolioAudit.compute(h,new Map([
  ["AAA",{price:120,date:"2026-10-30",source:"TejHQ"}],
  ["BBB",{error:"not found"}]
 ]));
 assert.equal(first.totalValue,null);
 assert.equal(first.totalGain,null);
 assert.equal(first.priced,1);
 assert.match(first.warnings.join(" "),/unavailable|missing/i);
 const mixed=w.MSKPortfolioAudit.compute(h,new Map([
  ["AAA",{price:120,date:"2026-10-30",source:"TejHQ"}],
  ["BBB",{price:170,date:"2026-10-29",source:"TejHQ"}]
 ]));
 assert.equal(mixed.totalValue,null);
 assert.equal(mixed.commonDate,null);
 assert.match(mixed.warnings.join(" "),/Different EOD dates/);
 w.close();
});

test("Dashboard evidence displays source-dated metrics without inventing fundamentals",()=>{
 const w=build(),d=w.document;
 d.getElementById("loadSample").click();
 const region=d.getElementById("dashboardEvidence");
 assert.ok(region);
 assert.match(region.textContent,/Snapshot & data confidence/);
 assert.match(region.textContent,/DEMO01/);
 assert.match(region.textContent,/SYNTHETIC|simulated/i);
 assert.match(region.textContent,/No independently verified company filings available/);
 assert.match(region.textContent,/EMA 20 \/ EMA 50/);
 assert.match(region.textContent,/Historical range/);
 assert.equal(region.dataset.source,"synthetic");
 const action=[...region.querySelectorAll("button")].find(b=>b.textContent==="Review technicals");
 assert.ok(action);
 action.click();
 assert.equal(w.MSKDashboard.activeTab(),"technical");
 assert.equal(new URL(w.location.href).pathname,"/technical.html");
 w.close();
});
test("Dashboard evidence denies mismatched symbol and opens real import dialog",()=>{
 const w=build(),d=w.document;
 d.getElementById("loadSample").click();
 const ticker=d.getElementById("ticker");
 ticker.value="UNLOADED";
 ticker.dispatchEvent(new w.Event("input",{bubbles:true}));
 const section=d.getElementById("dashboardEvidence");
 assert.match(section.textContent,/No matching source-dated research/);
 assert.doesNotMatch(section.textContent,/EMA 20 \/ EMA 50/);
 const button=[...section.querySelectorAll("button")].find(b=>b.textContent==="Import source data");
 assert.ok(button);
 button.click();
 assert.equal(d.getElementById("importModal").hidden,false);
 w.close();
});
test("Dashboard evidence shows verified historical session but not live quotes",async()=>{
 const w=build(),d=w.document,F=w.MSKWeb.features;
 const rows=Array.from({length:60},(_,i)=>{
   const date=new Date(Date.now()-(60-i)*86400000).toISOString().slice(0,10);
   const p=300+i*0.5;
   return {date,open:p-1,high:p+2,low:p-2,close:p,volume:1000+i};
 });
 w.fetch=async()=>({ok:true,json:async()=>({meta:{symbol:"BEL",exchange:"NSE"},data:rows})});
 F.choose("BEL",false);
 await new Promise(resolve=>setTimeout(resolve,120));
 const section=d.getElementById("dashboardEvidence");
 assert.equal(section.dataset.source,"tej_eod");
 assert.match(section.textContent,/NSE historical EOD via TejHQ/);
 assert.match(section.textContent,/Historical end-of-day series, not a live quote/);
 assert.match(section.textContent,/₹/);
 assert.match(section.textContent,/Fundamental analysis is incomplete/);
 assert.equal(section.dataset.asof,rows.at(-1).date);
 w.close();
});
