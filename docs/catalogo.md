# Formato do catálogo de estratégias que o cérebro lê

Um ficheiro JSON: uma lista de objetos (ou um objeto com a chave `estrategias`). Campos:

| Campo | Obrigatório | O que é |
|---|---|---|
| `id` | sim | identificador único e estável |
| `nome` | sim | nome da estratégia |
| `origem` | sim | `existente` (já criada pelo Jorge) ou `pesquisa` (encontrada online) |
| `fonte` | não | URL, ou repositório/pasta e ficheiro |
| `familia` | não | tendência, rutura, reversão, momento, ... |
| `mercados` | não | lista, por exemplo `["XAUUSD", "US30"]` |
| `timeframes` | não | lista: M15, H1, H4, D1 |
| `regras` | não | entrada, saída, stop e alvo em texto |
| `resultados` | não | o que a fonte afirma, em texto |
| `estado` | não | validada, falhou, por testar, ... |
| `notas` | não | texto livre |
| `spec` | não | a estratégia nos blocos do cérebro (abaixo). Com `spec`, o cérebro testa-a sozinho |
| `spec_nota` | não | o que a `spec` muda face às regras da fonte |

Campos a mais são ignorados. `spec` só deve existir quando os blocos traduzem fielmente as regras.

## `spec`

```json
{"mode": "both",
 "entry": [{"block": "donchian", "params": {"n": 20}}],
 "exit": [{"block": "donchian", "params": {"n": 10}}],
 "stop": {"kind": "fixed", "atr": 2.0},
 "take_atr": null, "max_hold": null, "vol_target": null}
```

- `mode`: long, short ou both. `entry`: 1 a 3 blocos, todos têm de concordar, e pelo menos um direcional.
- `exit`: 0 a 2 blocos direcionais, lidos no sentido contrário; basta um. Sem blocos de saída, é preciso `max_hold` ou `exit_hour`.
- `stop`: null, `fixed`, `trail` ou `range`, de 1.0 a 5.0 ATR. O `range` fica no lado oposto do `hour_range` da entrada, que é obrigatório, e nunca mais longe do que esses ATR. `take_atr`: 1.0 a 8.0. `max_hold`: 1 a 120 barras.
- Opcionais, a omitir quando não se usam: `exit_hour` (0 a 23) fecha quando chega essa hora da corretora; `breakeven` (0.5 a 4.0 ATR) passa o stop para o preço de entrada depois desse ganho; `take_r` (1.0 a 4.0) e `breakeven_r` (0.5 a 2.0) são o alvo e essa passagem em múltiplos da distância do stop, em vez de `take_atr` e `breakeven`; `daily_max` (1 a 3) limita as entradas por dia da corretora.

| Bloco | Família | Parâmetros (entre o mínimo e o máximo) | Leitura na compra | Direcional |
|---|---|---|---|---|
| `sma_side` | tendência | n: [10, 20, 50, 100, 150, 200] | o fecho está acima da média de 100 barras | sim |
| `ema_cross` | tendência | fast: [5, 10, 20, 30, 50], slow: [60, 80, 100, 150, 200] | a EMA 20 está acima da EMA 100 | sim |
| `adx` | tendência | n: [7, 14, 21], level: [15, 20, 25, 30] | o ADX(14) passa de 25 e aponta para cima | sim |
| `roc` | momento | n: [10, 20, 60, 120, 250], pct: [0, 2, 5, 10] | o preço subiu mais de 5% em 60 barras | sim |
| `macd` | momento | fast: [8, 12, 16], slow: [21, 26, 35], signal: [5, 9, 13] | o histograma do MACD(12,26,9) é positivo | sim |
| `donchian` | rutura | n: [5, 10, 20, 40, 55, 100, 200] | o fecho rompe o máximo das 40 barras anteriores | sim |
| `band_break` | rutura | n: [10, 20, 50], k: [1.0, 1.5, 2.0, 2.5] | o fecho está 2 desvios acima da média de 20 | sim |
| `rsi` | reversão | n: [2, 3, 5, 14], level: [5, 10, 20, 30, 40, 50] | o RSI(5) está abaixo de 30 | sim |
| `stretch` | reversão | n: [5, 10, 20, 50], k: [0.0, 0.5, 1.0, 1.5, 2.0, 2.5] | o fecho está 1,5 desvios abaixo da média de 20 | sim |
| `close_location` | reversão | level: [0.1, 0.2, 0.3, 0.4] | o fecho fica nos 30% inferiores da barra | sim |
| `streak` | reversão | n: [2, 3, 4, 5] | 4 fechos seguidos a descer | sim |
| `calm` | volatilidade | pct: [20, 35, 50, 65, 80] | a volatilidade está nos 50% mais calmos das últimas 252 barras | não |
| `wild` | volatilidade | pct: [20, 35, 50, 65, 80] | a volatilidade está nos 50% mais agitados das últimas 252 barras | não |
| `volume_surge` | volume | n: [10, 20, 50], x: [1.0, 1.25, 1.5, 2.0, 3.0] | o volume passa de 1,5 vezes a média de 20 barras | não |
| `supertrend` | tendência | n: [7, 10, 14, 21], k: [1.5, 2.0, 3.0, 4.0] | o Supertrend(14; 3) aponta para cima | sim |
| `day_break` | rutura | days: [1, 2, 3, 5, 10] | o fecho rompe o máximo dos 3 dias anteriores | sim |
| `open_range` | rutura | bars: [1, 2, 4, 8, 12] | o fecho rompe o máximo das primeiras 4 barras do dia | sim |
| `hour_range` | rutura | start: 0 a 15, hours: [2, 3, 4, 5, 6, 8] | o fecho rompe o máximo feito entre as 08h e as 13h (hora da corretora) | sim |
| `utc_range` | rutura | start: 0 a 15, hours: [2, 3, 4, 5, 6, 8], within: [2, 4, 6, 8, 12], margin: [0.0, 0.05, 0.1, 0.25] | nas 8 horas seguintes, o fecho rompe o máximo feito entre as 00h e as 04h UTC, com 0,05 ATR de margem; acerta a hora de verão | sim |
| `range_size` | volatilidade | start e hours como em `hour_range`, least: [0.0, 0.1, 0.2, 0.3, 0.5, 1.0], most: [0.3, 0.5, 1.0, 1.6, 2.5, 5.0] | o intervalo entre as 03h e as 08h mede de 0,3% a 1,6% do preço | não |
| `noise_area` | rutura | days: [5, 10, 14, 20, 25], k: [0.75, 1.0, 1.25, 1.5] | na sessão de Nova Iorque (16h30 às 23h da corretora), o fecho está acima de 1,25 vezes o movimento normal a essa hora | sim |
| `noise_over` | rutura | os mesmos | saída da anterior: o fecho volta para dentro da banda ou do VWAP da sessão | sim |
| `stoch` | reversão | n: [5, 8, 14, 21], level: [10, 20, 30] | o Estocástico(14) está abaixo de 20 | sim |
| `engulf` | padrão | body: [1.0, 1.25, 1.5, 2.0] | uma barra de subida envolve a anterior (corpo 1,5 vezes maior) | sim |
| `squeeze` | volatilidade | n: [20, 50], pct: [10, 20, 35, 50] | as bandas de 50 barras estão entre as 35% mais estreitas das últimas 100 | não |
| `session` | horário | start: 0 a 23, hours: [1, 2, 3, 4, 6, 8, 10, 12] | a barra abriu entre as 12h e as 18h (hora da corretora) | não |
| `weekday` | horário | day: [0, 1, 2, 3, 4] | é quarta-feira | não |
| `vwap` | tendência | k: [0.0, 0.5, 1.0, 2.0] | o fecho está mais de 1 ATR acima do VWAP do dia | sim |
