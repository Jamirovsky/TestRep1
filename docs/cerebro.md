# Cérebro

Uma plataforma de trading que inventa estratégias, testa-as, otimiza-as, escolhe o par e o timeframe e escreve o EA para o MT5. Mostra no navegador o que está a fazer, e porquê, enquanto o faz.

Corre só no teu computador. Não envia ordens. Usa um MT5 só dele, ligado a uma conta demo.

## Começar

Precisa de Python 3.10 ou mais recente. Na pasta do projeto:

```
pip install -e .[mt5]
cerebro demo
```

`cerebro demo` abre a plataforma com preços inventados, para a veres a trabalhar sem MT5. Usa `cerebro --pasta outra demo` se não os quiseres misturados com os dados a sério.

## Ligar ao MT5

```
cerebro mt5 preparar "C:\Program Files\MetaTrader 5" C:\Users\jorge\MT5-Cerebro
C:\Users\jorge\MT5-Cerebro\terminal64.exe /portable
cerebro abrir
```

O primeiro comando copia os programas de uma instalação para uma pasta nova. Não copia contas nem senhas. No segundo entras tu na conta demo e guardas a senha. Essa primeira abertura também cria a biblioteca `MQL5\Include`, sem a qual os EAs não compilam. Depois, em Definições, põe a comissão da corretora: o spread e o swap são lidos do MT5, a comissão não.

Em alternativa, pode ler os preços de um MT5 teu que já esteja aberto numa conta demo:

```
cerebro mt5 ler "C:\Program Files\Capital Point Trading MT5 Terminal"
```

Desse só lê: não o abre, não o fecha e não corre lá o testador, que obrigaria a fechá-lo e pararia os robôs. Pode acrescentar à Observação do Mercado os símbolos que lá faltem.

O cérebro recusa contas reais e recusa qualquer outra pasta que ele não tenha preparado.

## Trazer a base de estratégias

```
cerebro catalogo estrategias.json
```

O formato está em [catalogo.md](catalogo.md). As fichas com `spec` são testadas pelo cérebro logo depois das clássicas. Algumas fichas sem `spec` estão traduzidas em `cerebro/traducoes.py`, com o que muda em cada uma.

## Conta fictícia de ações

`cerebro carteira --abrir DATAS` começa agora uma conta fictícia que compra quedas nas ações do Nasdaq 100, com os preços diários em `data/acoes-D1`. `DATAS` é um JSON com os períodos em que cada ação esteve no índice. A conta partilha o capital: 8% por compra e 12 posições no máximo. O motor junta as barras novas a cada 6 horas, a página Contas fictícias mostra tudo, e só se avalia ao fim de 50 operações fechadas. Não envia ordens.

## Confirmar com ticks reais

`cerebro ticks MERCADO ESTRATÉGIA` refaz as operações com o bid e o ask de cada tick, lidos do MT5 que já estiver aberto. Não usa o testador, por isso não fecha nada nem pára robôs. Confirma os preços de entrada, de stop e de alvo do backtest, e não o código do EA: para isso continua a ser preciso o testador, num terminal à parte. Os ticks ficam guardados na pasta desse MT5, e por isso só recua 6 meses se não disseres outra coisa (`--meses`). Sem exame feito, só usa os dados de desenvolvimento.

## Custos novos, notas novas

Se a forma de medir custos mudar, pausa o motor, fecha a plataforma e corre `cerebro reavaliar metais-H4`. Mede os custos outra vez, volta a pontuar tudo o que se testou nesse mercado, mede a sorte de novo e corrige os exames já feitos, sem os contar duas vezes.

## O que ele faz, por ordem

1. **Preços.** Busca um grupo de pares num timeframe e guarda os custos de cada par. Os últimos 25% ficam selados.
2. **Inventar e testar.** Começa pelas estratégias clássicas e pelo catálogo, e depois muda, junta e simplifica as melhores. A decisão é no fecho de uma barra e a execução na abertura da seguinte. Se o stop e o alvo cabem na mesma barra, conta o stop. O spread cobrado é o de cada quarto de hora do dia, medido nos ticks dos últimos 10 dias úteis, a contar com o do primeiro tick, porque à volta da mudança do dia é muito maior.
3. **Medir a sorte.** Repete a procura em quatro cópias do mercado onde uma moeda decide se cada barra sobe ou desce. A melhor pontuação que lá aparece é a linha da sorte.
4. **Otimizar.** Só as que passam essa linha. Escolhe o centro de uma zona estável, e não o pico, e mostra o walk-forward e o Monte Carlo. Cada combinação conta como mais uma tentativa.
5. **Exame.** Primeiro procura mais duas vezes, do zero: se nenhuma chegar a uma ideia parecida, foi provavelmente acaso, e fica por aí. As duas procuras partem do mesmo catálogo. As ideias do catálogo e as montadas por ti não precisam disto, mas as variações que ele faz delas sim. Depois, uma única vez nos dados selados, com desconto por cada estratégia que já lá olhou.
6. **Par e timeframe.** Testa a estratégia em todos os pares e timeframes que já tem, e recomenda um que também esteja bem acompanhado pelos vizinhos.
7. **EA.** Para as que passaram no exame, escreve o `.mq5` e o `.set`. Quando pedes, compila-o e corre-o no testador do MT5 do cérebro, e compara as entradas com as do backtest.
8. **Contas fictícias.** Segue as que passaram com dinheiro a fingir, só em preços novos.

O EA recusa contas reais enquanto não mudares `PermitirContaReal`.

## O que não faz

- Não negoceia e não promete lucro. "Validada" quer dizer que passou nas verificações, com os custos que o MT5 mostra.
- Os timeframes são M15, M30, H1, H4 e D1. Regras de M1, M5 ou de ticks ficam no catálogo sem serem testadas.
- Não exprime ordens pendentes, stops no lado oposto de um intervalo nem alvos em múltiplos do risco. As ruturas entram no fecho da barra.
- A pontuação para nos 3,00. Com pouca história a sorte também lá chega, e aí o cérebro não valida nada.

## Código

| Ficheiro | O que tem |
|---|---|
| `cerebro/motor.py` | decide o passo seguinte e executa-o |
| `cerebro/oficina.py` | mercados, fichas, gráficos, matriz de pares e timeframes |
| `cerebro/otimizar.py` | grelha, walk-forward e Monte Carlo |
| `cerebro/leitor.py` | lê do teu terminal num processo que o Windows impede de abrir programas |
| `cerebro/carteira.py` | a conta fictícia de um grupo de ações |
| `cerebro/ticks.py` | refaz as operações com ticks reais |
| `cerebro/mt5.py` | dados, custos e testador do MT5 |
| `cerebro/mql5.py` | gera o EA |
| `cerebro/palco.py` | o que a página mostra ao vivo |
| `cerebro/servidor.py`, `cerebro/web/index.html` | a API e a página |
| `tradebrain/` | o motor de pesquisa por baixo |
