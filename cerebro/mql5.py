"""Escreve o EA de MT5 de uma estratégia.

As funções de sinal repetem, conta por conta, as do motor de testes, para o EA decidir o mesmo que o
backtest decidiu. `tests/test_cerebro_mql5.py` compila-as em C++ e confirma isso barra a barra.
"""

from __future__ import annotations

import re

from tradebrain.evaluate import knobs, look_up
from tradebrain.strategy import BLOCKS, MAX_HOLD, compares, normalize, spec_id

from . import pt

PERIODOS = {"1d": "D1", "4h": "H4", "1h": "H1", "30m": "M30", "15m": "M15", "5m": "M5"}

SINAIS = r"""
const int BARRAS=3000;   // história usada nas contas; chega para as médias lentas estabilizarem
const double NADA=DBL_MAX; // ainda sem valor
MqlRates R[];            // barras fechadas, da mais antiga para a mais recente
int      T=0;            // quantas

bool Ha(const double v) { return(v!=NADA); }

void Serie(double &x[],const int campo)
  {
   ArrayResize(x,T);
   for(int i=0;i<T;i++)
      x[i]=(campo==0 ? R[i].open : campo==1 ? R[i].high : campo==2 ? R[i].low : campo==3 ? R[i].close : (double)R[i].tick_volume);
  }

void Suaviza(const double &x[],const double alfa,const int aquece,double &r[])
  {
   ArrayResize(r,T);
   int vistos=0;
   double nivel=0;
   for(int i=0;i<T;i++)
     {
      r[i]=NADA;
      if(!Ha(x[i]))
         continue;
      if(vistos==0)
         nivel=x[i];
      nivel+=alfa*(x[i]-nivel);
      vistos++;
      if(vistos>=aquece)
         r[i]=nivel;
     }
  }

double Media(const int n,const int i)
  {
   if(i<n-1) return(NADA);
   double soma=0;
   for(int k=i-n+1;k<=i;k++) soma+=R[k].close;
   return(soma/n);
  }

double Desvio(const int n,const int i)
  {
   double m=Media(n,i);
   if(!Ha(m)) return(NADA);
   double soma=0;
   for(int k=i-n+1;k<=i;k++) soma+=(R[k].close-m)*(R[k].close-m);
   return(MathSqrt(soma/n));
  }

double Afastamento(const int n,const int i)
  {
   double d=Desvio(n,i);
   if(!Ha(d)) return(NADA);
   return(d>0 ? (R[i].close-Media(n,i))/d : 0.0);
  }

void MediaExp(const int n,double &r[])
  {
   double c[];
   Serie(c,3);
   Suaviza(c,2.0/(n+1),n,r);
  }

void Atr(const int n,double &r[])
  {
   double x[];
   ArrayResize(x,T);
   for(int i=0;i<T;i++)
     {
      double antes=(i>0 ? R[i-1].close : R[0].close);
      x[i]=MathMax(R[i].high,antes)-MathMin(R[i].low,antes);
     }
   Suaviza(x,1.0/n,n,r);
  }

double Extremo(const int lado,const int de,const int ate)
  {
   double v=(lado>0 ? R[de].high : R[de].low);
   for(int k=de+1;k<=ate;k++) v=(lado>0 ? MathMax(v,R[k].high) : MathMin(v,R[k].low));
   return(v);
  }

long Dia(const int i) { return((long)R[i].time/86400); }

double Rsi(const int n,const int i)
  {
   double g[],p[],sg[],sp[];
   ArrayResize(g,T);
   ArrayResize(p,T);
   for(int k=0;k<T;k++)
     {
      double m=(k>0 ? R[k].close-R[k-1].close : 0);
      g[k]=(k>0 ? MathMax(m,0.0) : NADA);
      p[k]=(k>0 ? MathMax(-m,0.0) : NADA);
     }
   Suaviza(g,1.0/n,n,sg);
   Suaviza(p,1.0/n,n,sp);
   if(!Ha(sg[i])) return(NADA);
   double soma=sg[i]+sp[i];
   return(soma!=0 ? 100*sg[i]/soma : 50.0);
  }

// posição da última barra entre as `janela` mais recentes: parte delas com valor igual ou menor
double Lugar(const double &x[],const int janela,const int i)
  {
   if(i<janela-1 || !Ha(x[i-janela+1])) return(NADA);
   int menores=0;
   for(int k=i-janela+1;k<=i;k++) if(x[k]<=x[i]) menores++;
   return((double)menores/janela);
  }

bool Passa(const double a,const double b,const int s) { return(Ha(a) && Ha(b) && (s>0 ? a>b : a<b)); }

//--- blocos: verdadeiro quando a condição se cumpre na barra i, lida para o lado s
bool B_sma_side(const int s,const int i,const int n) { return(Passa(R[i].close,Media(n,i),s)); }

bool B_ema_cross(const int s,const int i,const int fast,const int slow)
  {
   double a[],b[];
   MediaExp(fast,a);
   MediaExp(slow,b);
   return(Passa(a[i],b[i],s));
  }

bool B_adx(const int s,const int i,const int n,const int level)
  {
   double atr[],cima[],baixo[],sc[],sb[],dx[],adx[];
   Atr(n,atr);
   ArrayResize(cima,T);
   ArrayResize(baixo,T);
   for(int k=0;k<T;k++)
     {
      double c=(k>0 ? R[k].high-R[k-1].high : 0),b=(k>0 ? R[k-1].low-R[k].low : 0);
      cima[k]=(k==0 ? NADA : (c>b && c>0) ? c : 0.0);
      baixo[k]=(k==0 ? NADA : (b>c && b>0) ? b : 0.0);
     }
   Suaviza(cima,1.0/n,n,sc);
   Suaviza(baixo,1.0/n,n,sb);
   ArrayResize(dx,T);
   for(int k=0;k<T;k++)
     {
      dx[k]=NADA;
      if(!Ha(sc[k]) || !Ha(atr[k])) continue;
      double mais=(atr[k]!=0 ? 100*sc[k]/atr[k] : 0),menos=(atr[k]!=0 ? 100*sb[k]/atr[k] : 0);
      dx[k]=(mais+menos!=0 ? 100*MathAbs(mais-menos)/(mais+menos) : 0.0);
     }
   Suaviza(dx,1.0/n,n,adx);
   return(Ha(adx[i]) && adx[i]>level && (s>0 ? sc[i]>sb[i] : sb[i]>sc[i]));
  }

bool B_roc(const int s,const int i,const int n,const double pct)
  { return(i>=n && s*(R[i].close/R[i-n].close-1)>pct/100); }

bool B_macd(const int s,const int i,const int fast,const int slow,const int signal)
  {
   double a[],b[],linha[],sinal[];
   MediaExp(fast,a);
   MediaExp(slow,b);
   ArrayResize(linha,T);
   for(int k=0;k<T;k++) linha[k]=(Ha(a[k]) && Ha(b[k]) ? a[k]-b[k] : NADA);
   Suaviza(linha,2.0/(signal+1),signal,sinal);
   return(Ha(sinal[i]) && s*(linha[i]-sinal[i])>0);
  }

bool B_donchian(const int s,const int i,const int n) { return(i>=n && Passa(R[i].close,Extremo(s,i-n,i-1),s)); }

bool B_band_break(const int s,const int i,const int n,const double k)
  { double z=Afastamento(n,i); return(Ha(z) && s*z>k); }

bool B_stretch(const int s,const int i,const int n,const double k)
  { double z=Afastamento(n,i); return(Ha(z) && s*z<-k); }

bool B_rsi(const int s,const int i,const int n,const double level)
  { double v=Rsi(n,i); return(Ha(v) && (s>0 ? v<level : v>100-level)); }

bool B_close_location(const int s,const int i,const double level)
  {
   double alcance=R[i].high-R[i].low,v=(alcance!=0 ? (R[i].close-R[i].low)/alcance : 0.5);
   return(s>0 ? v<level : v>1-level);
  }

bool B_streak(const int s,const int i,const int n)
  {
   if(i<n) return(false);
   for(int k=i-n+1;k<=i;k++) if(s>0 ? R[k].close>=R[k-1].close : R[k].close<=R[k-1].close) return(false);
   return(true);
  }

double LugarVolatilidade(const int i)
  {
   double a[];
   Atr(14,a);
   for(int k=0;k<T;k++) if(Ha(a[k])) a[k]/=R[k].close;
   return(Lugar(a,252,i));
  }

bool B_calm(const int s,const int i,const int pct) { double v=LugarVolatilidade(i); return(Ha(v) && v<=pct/100.0); }

bool B_wild(const int s,const int i,const int pct) { double v=LugarVolatilidade(i); return(Ha(v) && v>=1-pct/100.0); }

bool B_volume_surge(const int s,const int i,const int n,const double x)
  {
   if(i<n) return(false);
   double soma=0;
   for(int k=i-n;k<i;k++) soma+=(double)R[k].tick_volume;
   return(soma!=0 && (double)R[i].tick_volume/(soma/n)>x);
  }

bool B_supertrend(const int s,const int i,const int n,const double k)
  {
   double atr[];
   Atr(n,atr);
   double lado=1,cima=DBL_MAX,baixo=-DBL_MAX,antes=0;
   bool comecou=false;
   for(int j=0;j<=i;j++)
     {
      if(!Ha(atr[j])) continue;
      if(!comecou) { antes=R[j].close; comecou=true; }
      double meio=(R[j].high+R[j].low)/2,topo=meio+k*atr[j],fundo=meio-k*atr[j];
      if(topo<cima || antes>cima) cima=topo;
      if(fundo>baixo || antes<baixo) baixo=fundo;
      if(R[j].close>cima) lado=1;
      else if(R[j].close<baixo) lado=-1;
      antes=R[j].close;
     }
   return(comecou && lado==s);
  }

bool B_day_break(const int s,const int i,const int days)
  {
   int ate=i;
   while(ate>=0 && Dia(ate)==Dia(i)) ate--;     // última barra do dia anterior
   int de=ate,dias=0;
   while(de>=0)
     {
      if(de==0 || Dia(de-1)!=Dia(de)) { dias++; if(dias==days) break; }
      de--;
     }
   return(ate>=0 && de>=0 && Passa(R[i].close,Extremo(s,de,ate),s));
  }

bool B_open_range(const int s,const int i,const int bars)
  {
   int de=i;
   while(de>0 && Dia(de-1)==Dia(i)) de--;
   return(i-de>=bars && Passa(R[i].close,Extremo(s,de,de+bars-1),s));
  }

double BordaHoras(const int lado,const int i,const int start,const int hours)
  {
   if((int)(((long)R[i].time/3600)%24)<start+hours) return(NADA);
   int de=-1,ate=-1;
   for(int k=i;k>=0 && Dia(k)==Dia(i);k--)
     {
      int h=(int)(((long)R[k].time/3600)%24);
      if(h<start || h>=start+hours) continue;
      if(ate<0) ate=k;
      de=k;
     }
   if(de<0) return(NADA);
   return(Extremo(lado,de,ate));
  }

bool B_hour_range(const int s,const int i,const int start,const int hours)
  { return(Passa(R[i].close,BordaHoras(s,i,start,hours),s)); }

// UTC a partir de um relógio de corretora 7 horas à frente de Nova Iorque: 2 horas de diferença, ou 3 no verão americano
long Utc(const int i)
  {
   long dia=(long)R[i].time/86400,z=dia+719468,era=z/146097,doe=z-era*146097;
   long yoe=(doe-doe/1460+doe/36524-doe/146096)/365,doy=doe-(365*yoe+yoe/4-yoe/100),mp=(5*doy+2)/153;
   long mes=(mp<10 ? mp+3 : mp-9),domingo=doy-(153*mp+2)/5+1-(dia+4)%7;
   bool verao=((mes>3 && mes<11) || (mes==3 && domingo>=8) || (mes==11 && domingo<1));
   return((long)R[i].time-(verao ? 3 : 2)*3600);
  }

bool B_utc_range(const int s,const int i,const int start,const int hours,const int within,const double margin)
  {
   long agora=Utc(i);
   int h=(int)(agora/3600%24),de=-1,ate=-1;
   if(h<start+hours || h>=start+hours+within) return(false);
   for(int k=i;k>=0;k--)
     {
      long t=Utc(k);
      if(t/86400!=agora/86400) break;
      int q=(int)(t/3600%24);
      if(q<start || q>=start+hours) continue;
      if(ate<0) ate=k;
      de=k;
     }
   if(de<0) return(false);
   double atr[];
   Atr(14,atr);
   return(Ha(atr[i]) && s*(R[i].close-Extremo(s,de,ate))>margin*atr[i]);
  }

bool B_range_size(const int s,const int i,const int start,const int hours,const double least,const double most)
  {
   double topo=BordaHoras(1,i,start,hours),fundo=BordaHoras(-1,i,start,hours);
   if(!Ha(topo) || !Ha(fundo)) return(false);
   double tamanho=100*(topo-fundo)/fundo;
   return(tamanho>=least && tamanho<=most);
  }

// sessão de Nova Iorque (9h30 às 16h) num relógio de corretora 7 horas à frente
int Minuto(const int i) { return((int)(((long)R[i].time/60)%1440)); }

bool NaSessao(const int i) { return(Minuto(i)>=990 && Minuto(i)<1380); }

int AbreSessao(const int i)
  {
   int de=i;
   for(int k=i;k>=0 && Dia(k)==Dia(i);k--) if(NaSessao(k)) de=k;
   return(de);
  }

double BandaRuido(const int lado,const int i,const int days,const double k)
  {
   if(!NaSessao(i)) return(NADA);
   int abre=AbreSessao(i),antes=abre-1,vistas=0;
   while(antes>=0 && !NaSessao(antes)) antes--;
   if(antes<0) return(NADA);
   double soma=0;
   for(int j=abre-1;j>=0 && vistas<days;j--)
      if(Minuto(j)==Minuto(i))
        {
         soma+=MathAbs(R[j].close/R[AbreSessao(j)].open-1);
         vistas++;
        }
   if(vistas<days) return(NADA);
   double base=(lado>0 ? MathMax(R[abre].open,R[antes].close) : MathMin(R[abre].open,R[antes].close));
   return(base*(1+lado*k*soma/days));
  }

double VwapSessao(const int i)
  {
   double soma=0,peso=0;
   for(int j=AbreSessao(i);j<=i;j++)
     {
      double v=(R[j].tick_volume>0 ? (double)R[j].tick_volume : 0.000000001);
      soma+=(R[j].high+R[j].low+R[j].close)/3*v;
      peso+=v;
     }
   return(soma/peso);
  }

bool B_noise_area(const int s,const int i,const int days,const double k)
  { return(Passa(R[i].close,BandaRuido(s,i,days,k),s)); }

bool B_noise_over(const int s,const int i,const int days,const double k)
  {
   double banda=BandaRuido(-s,i,days,k);
   if(!Ha(banda)) return(false);
   double vwap=VwapSessao(i);
   return(Passa(R[i].close,s<0 ? MathMax(banda,vwap) : MathMin(banda,vwap),s));
  }

bool B_stoch(const int s,const int i,const int n,const double level)
  {
   if(i<n-1) return(false);
   double topo=Extremo(1,i-n+1,i),fundo=Extremo(-1,i-n+1,i),v=(topo!=fundo ? 100*(R[i].close-fundo)/(topo-fundo) : 50.0);
   return(s>0 ? v<level : v>100-level);
  }

bool B_engulf(const int s,const int i,const double body)
  {
   if(i<1) return(false);
   double agora=s*(R[i].close-R[i].open),antes=s*(R[i-1].close-R[i-1].open);
   return(agora>0 && antes<0 && agora>=body*-antes && s*R[i].close>=s*R[i-1].open);
  }

bool B_squeeze(const int s,const int i,const int n,const int pct)
  {
   double w[];
   ArrayResize(w,T);
   for(int k=0;k<T;k++)
     {
      double d=(k>i-100 && k<=i ? Desvio(n,k) : NADA);
      w[k]=(Ha(d) ? d/Media(n,k) : NADA);
     }
   double v=Lugar(w,100,i);
   return(Ha(v) && v<=pct/100.0);
  }

bool B_session(const int s,const int i,const int start,const int hours)
  { return((int)((((long)R[i].time/3600)%24-start+24)%24)<hours); }

bool B_weekday(const int s,const int i,const int day) { return((int)((Dia(i)+3)%7)==day); }

bool B_vwap(const int s,const int i,const double k)
  {
   double atr[];
   double soma=0,peso=0;
   Atr(14,atr);
   if(!Ha(atr[i])) return(false);
   for(int j=i;j>=0 && Dia(j)==Dia(i);j--)
     {
      double v=(R[j].tick_volume>0 ? (double)R[j].tick_volume : 0.000000001);
      soma+=(R[j].high+R[j].low+R[j].close)/3*v;
      peso+=v;
     }
   return(s*(R[i].close-soma/peso)>k*atr[i]);
  }
"""

GESTAO = r"""
CTrade   ordem;
datetime ultimaBarra=0;

int OnInit()
  {
   if(AccountInfoInteger(ACCOUNT_TRADE_MODE)==ACCOUNT_TRADE_MODE_REAL && !PermitirContaReal)
     {
      Print("Este EA só corre em conta demo. Não abriu nada.");
      return(INIT_FAILED);
     }
   if(_Period!=PERIODO)
     {
      Print("Usa o timeframe em que a estratégia foi testada: ",EnumToString(PERIODO));
      return(INIT_FAILED);
     }
   ordem.SetExpertMagicNumber(Magico);
   ordem.SetTypeFillingBySymbol(_Symbol);
   return(INIT_SUCCEEDED);
  }

bool Entra(const int s)
  {
   const int i=T-1;
   return(__ENTRA__);
  }

bool Sai(const int lado)
  {
   const int i=T-1,s=-lado;
   return(__SAI__);
  }

// dias contados a partir da hora de fecho: muda quando o relógio passa por ela
long Turno(const datetime t) { return(((long)t-HoraDeFecho*3600)/86400); }

// distância do primeiro stop, para uma entrada a este preço decidida na barra i
double Risco(const int lado,const double preco,const int i,const double atr)
  {
   double longe=__LONGE__;
   return(Ha(longe) ? MathMin(StopATR*atr,lado*(preco-longe)) : StopATR*atr);
  }

int EntradasHoje(const datetime barra)
  {
   int n=0;
   HistorySelect((datetime)((long)barra/86400*86400),TimeCurrent()+86400);
   for(int k=HistoryDealsTotal()-1;k>=0;k--)
     {
      ulong d=HistoryDealGetTicket(k);
      if(HistoryDealGetInteger(d,DEAL_MAGIC)==Magico && HistoryDealGetString(d,DEAL_SYMBOL)==_Symbol && HistoryDealGetInteger(d,DEAL_ENTRY)==DEAL_ENTRY_IN)
         n++;
     }
   return(n);
  }

ulong MinhaPosicao()
  {
   for(int k=PositionsTotal()-1;k>=0;k--)
     {
      ulong bilhete=PositionGetTicket(k);
      if(bilhete>0 && PositionGetString(POSITION_SYMBOL)==_Symbol && PositionGetInteger(POSITION_MAGIC)==Magico)
         return(bilhete);
     }
   return(0);
  }

double Acerta(const double preco)
  {
   double passo=SymbolInfoDouble(_Symbol,SYMBOL_TRADE_TICK_SIZE);
   return(NormalizeDouble(MathRound(preco/passo)*passo,_Digits));
  }

double Tamanho(const double preco,const double distancia)
  {
   double valor=SymbolInfoDouble(_Symbol,SYMBOL_TRADE_TICK_VALUE)/SymbolInfoDouble(_Symbol,SYMBOL_TRADE_TICK_SIZE);
   double capital=AccountInfoDouble(ACCOUNT_EQUITY),parte=1.0;
   if(VolatilidadeVisada>0)
     {
      double soma=0,quadrado=0;
      for(int k=T-20;k<T;k++) { double g=MathLog(R[k].close/R[k-1].close); soma+=g; quadrado+=g*g; }
      double anual=MathSqrt(MathMax(quadrado/20-soma/20*soma/20,0.0))*MathSqrt(BARRAS_POR_ANO);
      parte=MathMin(1.0,VolatilidadeVisada/MathMax(anual,0.000000001));
     }
   double lotes=(distancia>0 ? capital*RiscoPct/100/(distancia*valor) : capital*ExposicaoPct/100/(preco*valor))*parte;
   double passo=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_STEP),minimo=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_MIN);
   lotes=MathMin(MathFloor(lotes/passo+0.0000001)*passo,SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_MAX));
   if(lotes<minimo)
     {
      PrintFormat("O risco pedido dá menos do que o lote mínimo (%.2f): não abro.",minimo);
      return(0);
     }
   return(lotes);
  }

void Abre(const int lado,const double atr)
  {
   if(SpreadMaximo>0 && SymbolInfoInteger(_Symbol,SYMBOL_SPREAD)>SpreadMaximo)
      return;
   double preco=SymbolInfoDouble(_Symbol,lado>0 ? SYMBOL_ASK : SYMBOL_BID);
   double risco=Risco(lado,preco,T-1,atr);
   if(StopATR>0 && risco<=0)
      return;
   double lotes=Tamanho(preco,risco);
   if(lotes<=0)
      return;
   double alvo=(AlvoR>0 ? AlvoR*risco : AlvoATR*atr);
   double sl=(StopATR>0 ? Acerta(preco-lado*risco) : 0),tp=(alvo>0 ? Acerta(preco+lado*alvo) : 0);
   if(lado>0) ordem.Buy(lotes,_Symbol,0,sl,tp,ID_ESTRATEGIA);
   else       ordem.Sell(lotes,_Symbol,0,sl,tp,ID_ESTRATEGIA);
  }

void OnTick()
  {
   datetime barra=iTime(_Symbol,_Period,0);
   if(barra==ultimaBarra || barra==0)
      return;
   T=CopyRates(_Symbol,_Period,1,BARRAS,R);
   if(T<300)
      return;
   ultimaBarra=barra;
   double atr[];
   Atr(14,atr);
   ulong bilhete=MinhaPosicao();
   if(bilhete>0)
     {
      int lado=(PositionGetInteger(POSITION_TYPE)==POSITION_TYPE_BUY ? 1 : -1);
      int passaram=iBarShift(_Symbol,_Period,(datetime)PositionGetInteger(POSITION_TIME));
      bool fecha=(HoraDeFecho>=0 && Turno(barra)>Turno(iTime(_Symbol,_Period,passaram)));
      if(Sai(lado) || fecha || (BarrasNoMaximo>0 && passaram>=BarrasNoMaximo))
        {
         if(!ordem.PositionClose(bilhete))
            return;
         bilhete=0;
        }
      else
         if((StopMovel || EmpateATR>0 || EmpateR>0) && StopATR>0 && passaram>0 && passaram<T)
           {
            double entrada=PositionGetDouble(POSITION_PRICE_OPEN),atual=PositionGetDouble(POSITION_SL);
            double melhor=Extremo(lado,T-passaram,T-1);
            melhor=(lado>0 ? MathMax(melhor,entrada) : MathMin(melhor,entrada));
            double medida=atr[T-1-passaram],risco=Risco(lado,entrada,T-1-passaram,medida),novo=(StopMovel ? melhor : entrada)-lado*risco;
            double empate=(EmpateR>0 ? EmpateR*risco : EmpateATR*medida);
            if(empate>0 && lado*(melhor-entrada)>=empate)
               novo=(lado>0 ? MathMax(novo,entrada) : MathMin(novo,entrada));
            novo=Acerta(novo);
            if(lado*(novo-atual)>_Point/2 && lado*(SymbolInfoDouble(_Symbol,lado>0 ? SYMBOL_BID : SYMBOL_ASK)-novo)<=0)
              {
               ordem.PositionClose(bilhete);    // o preço já passou o stop novo, e a corretora recusava-o
               return;
              }
            if(atual==0 || lado*(novo-atual)>_Point/2)
               ordem.PositionModify(bilhete,novo,PositionGetDouble(POSITION_TP));
           }
     }
   if(bilhete>0 || !Ha(atr[T-1]))
      return;
   if(HoraDeFecho>=0 && Turno(barra)>Turno(R[T-1].time))
      return;                                   // a hora de fecho chegou antes de a ordem poder entrar
   if(EntradasPorDia>0 && EntradasHoje(barra)>=EntradasPorDia)
      return;
   bool compra=(__COMPRA__) && Entra(1) && !Sai(1);
   bool vende=(__VENDE__) && Entra(-1) && !Sai(-1);
   if(compra!=vende)
      Abre(compra ? 1 : -1,atr[T-1]);
  }

//--- no testador, deixa o resultado onde o cérebro o vai buscar
double OnTester()
  {
   int f=FileOpen("cerebro\\"+ID_ESTRATEGIA+"_"+_Symbol+".csv",FILE_WRITE|FILE_CSV|FILE_ANSI|FILE_COMMON,';');
   if(f==INVALID_HANDLE)
      return(0);
   FileWrite(f,"#","lucro",TesterStatistics(STAT_PROFIT),"fator",TesterStatistics(STAT_PROFIT_FACTOR),"operacoes",TesterStatistics(STAT_TRADES),
             "queda_pct",TesterStatistics(STAT_EQUITYDD_PERCENT),"sharpe",TesterStatistics(STAT_SHARPE_RATIO),"deposito",TesterStatistics(STAT_INITIAL_DEPOSIT));
   HistorySelect(0,TimeCurrent());
   for(int k=0;k<HistoryDealsTotal();k++)
     {
      ulong d=HistoryDealGetTicket(k);
      if(HistoryDealGetInteger(d,DEAL_MAGIC)!=Magico && HistoryDealGetInteger(d,DEAL_ENTRY)==DEAL_ENTRY_IN)
         continue;
      if(HistoryDealGetInteger(d,DEAL_TYPE)>DEAL_TYPE_SELL)
         continue;
      FileWrite(f,(long)HistoryDealGetInteger(d,DEAL_TIME),HistoryDealGetInteger(d,DEAL_ENTRY),HistoryDealGetInteger(d,DEAL_TYPE),HistoryDealGetDouble(d,DEAL_VOLUME),
                HistoryDealGetDouble(d,DEAL_PRICE),HistoryDealGetDouble(d,DEAL_PROFIT)+HistoryDealGetDouble(d,DEAL_SWAP)+HistoryDealGetDouble(d,DEAL_COMMISSION));
     }
   FileClose(f);
   return(TesterStatistics(STAT_SHARPE_RATIO));
  }
"""


def _entrada(role: str, i: int, param: str) -> str:
    return f"{'Entrada' if role == 'entry' else 'Saida'}{i + 1}_{param}"


def _condicao(spec: dict, role: str, juntar: str, vazio: str) -> str:
    partes = [f"B_{c['block']}(s,i,{','.join(_entrada(role, k, p) for p in _parametros(c))})" for k, c in enumerate(spec[role])]
    return juntar.join(partes) or vazio


def _parametros(c: dict) -> list[str]:
    return list(BLOCKS[c["block"]].params)  # a ordem dos argumentos das funções B_*


def _num(v) -> str:
    return repr(v) if isinstance(v, int) else f"{v:g}" if "." in f"{v:g}" else f"{v:.1f}"


def magico(spec: dict) -> int:
    return 700_000_000 + int(spec_id(spec)[:7], 16) % 99_999_999


def ficheiro(spec: dict, simbolo: str, intervalo: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "", f"Cerebro_{spec_id(spec)[:6]}_{simbolo}_{PERIODOS[intervalo]}")


def gerar(spec: dict, simbolo: str, intervalo: str, por_ano: float, estado: str = "idea") -> str:
    """O código completo do EA."""
    spec = normalize(spec)
    if compares(spec):
        raise ValueError("esta estratégia compara símbolos entre si, e um EA negoceia só um")
    sid = spec_id(spec)
    linhas = [f"//| {r['rotulo']}: {r['texto']}" for r in pt.descrever(spec)]
    entradas = [f'input group "Regras"']
    for role in ("entry", "exit"):
        for k, c in enumerate(spec[role]):
            for p in _parametros(c):
                v = c["params"][p]
                entradas.append(f"input {'int' if isinstance(v, int) else 'double'} {_entrada(role, k, p)}={_num(v)}; // {BLOCKS[c['block']].label}: {p}")
    stop = spec["stop"]
    entradas += ['input group "Gestão da posição"', f"input double StopATR={_num(float(stop['atr'] if stop else 0))}; // Stop em ATR (0 = sem stop)",
                 f"input bool StopMovel={'true' if stop and stop['kind'] == 'trail' else 'false'}; // O stop segue o melhor preço",
                 f"input double AlvoATR={_num(float(spec['take_atr'] or 0))}; // Alvo em ATR (0 = sem alvo)",
                 f"input int BarrasNoMaximo={spec['max_hold'] or 0}; // Fecha ao fim de tantas barras (0 = nunca)",
                 f"input int HoraDeFecho={spec.get('exit_hour', -1)}; // Fecha quando chega esta hora da corretora (-1 = nunca)",
                 f"input double EmpateATR={_num(float(spec.get('breakeven', 0)))}; // Passa o stop para a entrada após este ganho em ATR (0 = nunca)",
                 f"input double AlvoR={_num(float(spec.get('take_r', 0)))}; // Alvo em múltiplos do risco (0 = usa o alvo em ATR)",
                 f"input double EmpateR={_num(float(spec.get('breakeven_r', 0)))}; // Passa o stop para a entrada após este ganho, em múltiplos do risco (0 = nunca)",
                 f"input int EntradasPorDia={spec.get('daily_max', 0)}; // Entradas por dia, no máximo (0 = sem limite)",
                 'input group "Risco"', "input double RiscoPct=0.5; // Risco por operação, em % do capital (com stop)",
                 "input double ExposicaoPct=100; // Valor da posição, em % do capital (sem stop)",
                 f"input double VolatilidadeVisada={_num(float(spec['vol_target'] or 0))}; // Reduz o tamanho em mercado agitado (0 = não)",
                 "input int SpreadMaximo=0; // Não abre com spread maior, em pontos (0 = sem limite)",
                 "input bool PermitirContaReal=false; // Fica em falso: só conta demo",
                 f"input long Magico={magico(spec)}; // Número que identifica as ordens deste EA"]
    longe = "NADA"
    if stop and stop["kind"] == "range":
        k = next(k for k, c in enumerate(spec["entry"]) if c["block"] == "hour_range")
        longe = f"BordaHoras(-lado,i,{_entrada('entry', k, 'start')},{_entrada('entry', k, 'hours')})"
    gestao = (GESTAO.replace("__LONGE__", longe).replace("__ENTRA__", _condicao(spec, "entry", " && ", "false")).replace("__SAI__", _condicao(spec, "exit", " || ", "false"))
              .replace("__COMPRA__", "false" if spec["mode"] == "short" else "true").replace("__VENDE__", "false" if spec["mode"] == "long" else "true"))
    return "\n".join([
        "//+------------------------------------------------------------------+",
        f"//| {pt.nome(spec)}", f"//| Escrito pelo Cérebro para {simbolo} {PERIODOS[intervalo]}. Estado: {pt.ESTADOS[estado]}", *linhas,
        "//+------------------------------------------------------------------+",
        '#property copyright "Cérebro"', '#property version "1.00"', "#include <Trade\\Trade.mqh>", "",
        f'const string ID_ESTRATEGIA="{sid}";', f"const ENUM_TIMEFRAMES PERIODO=PERIOD_{PERIODOS[intervalo]};",
        f"const double BARRAS_POR_ANO={por_ano:.1f};", "", *entradas, "", "//--- sinais", SINAIS.strip(), "//--- fim dos sinais", GESTAO and gestao.strip(), ""])


def otimizacao(spec: dict) -> str:
    """Ficheiro .set com os intervalos a otimizar no testador do MT5."""
    linhas = []
    for caminho, grelha in knobs(normalize(spec)):
        nome = _entrada(caminho[0], caminho[1], caminho[3]) if caminho[0] in ("entry", "exit") else {
            "stop": "StopATR", "take_atr": "AlvoATR", "max_hold": "BarrasNoMaximo", "vol_target": "VolatilidadeVisada",
            "exit_hour": "HoraDeFecho", "breakeven": "EmpateATR", "take_r": "AlvoR", "breakeven_r": "EmpateR", "daily_max": "EntradasPorDia"}[caminho[0]]
        v = look_up(spec, caminho)
        k = min(range(len(grelha)), key=lambda j: abs(grelha[j] - v))
        baixo, alto = grelha[max(k - 1, 0)], grelha[min(k + 1, len(grelha) - 1)]
        passo = max(1, (alto - baixo) // 4) if isinstance(v, int) else round((alto - baixo) / 4, 4)
        linhas.append(f"{nome}={v}||{baixo}||{passo}||{alto}||Y")
    return "\n".join(linhas) + "\n"
