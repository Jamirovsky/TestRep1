# TradeBrain

> **Cérebro**: a plataforma visual por cima deste motor, ligada ao MetaTrader 5. Ver [docs/cerebro.md](docs/cerebro.md).

Um cérebro de pesquisa de trading que trabalha sozinho. Escolhe mercados, inventa estratégias, testa-as
com honestidade, segue as melhores com dinheiro fictício, lembra-se de tudo, e conta-te o que fez e
porquê. Corre no teu computador, com uma aplicação no navegador e uma linha de comandos.

Só faz pesquisa e contas fictícias. Nunca se liga a uma corretora nem dá uma ordem a sério.

## Começar

Precisa do Python 3.10 ou mais recente.

```bash
pip install -e .
tradebrain serve          # depois abre http://127.0.0.1:8765
```

Carrega em **Ligar piloto automático**. Não precisa de mais nada: encontra um mercado e continua a partir
daí. Podes fechar a página. Ele continua enquanto o `tradebrain serve` estiver a correr, e retoma onde
ficou quando o voltares a abrir.

Fala sozinho quando há algo importante: uma estratégia fez o exame, um mercado está terminado, uma conta
fictícia foi aberta ou fechada ou tem ordens para a próxima abertura, ou algo se avariou. Encontras isso
na conversa, e um ponto no separador Início avisa-te nas outras páginas. No Início também podes pedir que
o diga em voz alta, ou que mostre uma notificação quando estás a ver outra coisa, enquanto a página
estiver aberta num separador.

Podes falar com ele, a escrever ou com o botão Falar:

> resumo · o que estás a fazer · porquê? · é sorte? · melhores estratégias · explica 7f48 ·
> o que aprendeste · contas fictícias · foca-te em cripto · favorece momento · evita vendas ·
> adiciona NVDA, AMD, MSFT · segue 7f48 · lembra-te que … · pausa

Percebe estes pedidos ditos de muitas maneiras, com ou sem acentos, e perdoa gralhas, mas só estes:
compara o que dizes com uma lista fixa, tudo no teu computador. Também os percebe em inglês, mas responde
em português. Para falares com ele à vontade, liga-o ao Claude.

Também dá para fazer tudo na linha de comandos, onde os nomes dos comandos são em inglês:

```bash
tradebrain autopilot                                                 # corre até não haver nada de útil (--forever para continuar)
tradebrain ask o que aprendeste                                      # a mesma conversa
tradebrain data fetch us-etfs SPY QQQ IWM EFA TLT GLD                # juntar tu um mercado: barras diárias do Yahoo
tradebrain data fetch crypto BTCUSDT ETHUSDT --source binance --start 2017-08-01
tradebrain research -u us-etfs                                       # uma pesquisa
tradebrain list -u us-etfs                                           # o que tem na memória
tradebrain show <id>                                                 # uma estratégia em português corrente
tradebrain research -u us-etfs --develop <id>                        # melhorar essa estratégia
tradebrain paper start <id> -u us-etfs                               # segui-la com dinheiro fictício
```

Também podes usar os teus ficheiros CSV (`tradebrain data import NOME A.csv B.csv`, com as colunas
date, open, high, low, close, volume).

## Falar à vontade, através do Claude

O Claude, o modelo de IA da Anthropic, pode tratar da conversa. Aí podes dizer o que quiseres, em qualquer
língua: "como correu a noite, e devo acreditar nisso?", "deixa de perder tempo com moedas", ou "compra
quando fecha acima da média de 50 dias e vende ao fim de duas semanas: isto funciona em ações americanas?"
Ele procura a resposta na memória do cérebro, e faz o que pedes com os mesmos controlos que tu tens.

Usa a tua conta na [Claude Console](https://platform.claude.com), com faturação própria, separada de uma
assinatura do claude.ai.

```bash
pip install -e ".[claude]"
ant auth login            # ou define ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
tradebrain claude on      # ou marca "Falar à vontade, através do Claude" no Início
```

Para usares uma [chave de API](https://platform.claude.com/keys/api-keys) no Windows, corre
`setx ANTHROPIC_API_KEY a-tua-chave`, abre um terminal novo, e inicia o TradeBrain a partir dele.

- **O que é enviado.** Quando dizes algo: a tua mensagem, até 40 mensagens recentes, as tuas notas, e o
  que o Claude consultar para responder. Nada é enviado enquanto estás calado, e a pesquisa em si nunca usa
  o Claude. O modelo exige uma conta com a retenção de dados normal da Anthropic, de 30 dias.
- **Quanto custa.** Cerca de 2 a 10 cêntimos de dólar por resposta, aos preços de dezembro de 2026. É um
  valor calculado, não medido; a Console mostra o que gastas mesmo.
- **O que pode fazer.** Ligar, pausar e orientar o piloto automático, carregar mercados, abrir e fechar
  contas fictícias, guardar notas, e testar estratégias que descrevas. As linhas "Feito" por baixo de uma
  resposta vêm do programa, não do Claude, para veres o que mudou de facto.
- **O que não pode fazer.** Abrir dados selados, negociar dinheiro a sério, ou ler as notícias.

Se não conseguir chegar ao Claude, diz porquê e não faz nada. `tradebrain claude off` volta aos pedidos da
lista fixa.

## Como funciona

**Decidir.** A cada passo, o piloto automático pergunta o que mais vale a pena fazer, faz, e escreve
porquê. Por esta ordem: ir buscar preços novos, rever as contas fictícias, abrir outras, estudar um
mercado, procurar um mercado novo, descansar. Todos os mercados passam pelo mesmo: estuda-o, descobre o
que a sorte sozinha conseguiria ali, examina as melhores ideias, e depois deixa-o em paz até haver preços
novos. Três botões no Início controlam o que pode fazer sem perguntar.

**Inventar.** Uma estratégia é uma pequena receita feita de 31 blocos (tendência, momento, rutura,
reversão, volatilidade, volume, padrões, horário, comparação), mais saídas, stops, alvos e tamanho das posições.
O cérebro começa por ideias dos manuais, e depois altera-as, combina-as e simplifica-as.

Os blocos de comparação olham para o mercado inteiro: compram o símbolo mais forte do grupo, ou o que ficou
para trás, ou só negoceiam quando a maioria acompanha. Precisam de um mercado com pelo menos dois símbolos.
Quando o cérebro aprende blocos novos, volta uma vez aos mercados que já tinha dado por estudados, sem
passar do limite de ideias de cada um.

**Não andar às voltas.** Guarda a melhor estratégia *de cada tipo*, e:

- uma estratégia que se move como outra que já tem (mais de 90% igual) é uma cópia, por muito diferentes
  que as regras pareçam, e só fica se for claramente melhor, no lugar da antiga;
- cada desenho tem no máximo 12 afinações, por isso não pode polir a mesma ideia para sempre;
- uma estratégia cujas variações desiludem é cada vez menos usada, e quando só lhe ocorrem repetições,
  começa do zero;
- cada mercado tem um número limitado de ideias (uma por cada barra do histórico com que pode aprender),
  menos se quase nada de novo merecer ficar, e depois é deixado em paz.

**Lembrar.** Todas as ideias testadas ficam num só ficheiro, `workspace/brain.db`, incluindo as que
falharam. O cérebro usa-o para saltar ideias que já tentou, preferir blocos e métodos que resultaram, e
levar lições de uns mercados para outros. Faz cópias desse ficheiro: é o cérebro. Não vai para o git.

**Não se enganar a si próprio.** Quem testa ideias suficientes acaba por ver algumas brilhantes por sorte.
Por isso:

- O quarto mais recente do histórico de cada mercado fica selado. O cérebro nunca aprende com ele, e a
  data de corte nunca muda.
- A pontuação ignora o lucro que vem só de acompanhar o mercado.
- Uma ideia tem de bater a *sorte pura*: o cérebro repete a procura toda em quatro cópias do mercado onde
  uma moeda ao ar decide se cada barra sobe ou desce. Ali não há nada para encontrar, por isso a melhor
  pontuação a que chega é o que a sorte consegue. O que ficar abaixo disso nunca vê os dados selados.
- Outra procura tem de chegar ao mesmo. Antes de abrir os dados selados, o cérebro procura mais duas vezes, do
  zero e com o mesmo número de ideias, e pelo menos uma tem de chegar a uma ideia que se mova como esta (60% ou
  mais). O que só uma procura encontra costuma ser acaso. As ideias que trazes tu, ou o catálogo, não precisam
  disto, porque não saíram de uma procura. As variações que o cérebro faz delas já precisam.
- Também precisa de operações suficientes, de aguentar pequenas mudanças nos parâmetros e o dobro dos
  custos, e de funcionar na maioria dos símbolos.
- Cada estratégia vê os dados selados uma só vez, e uma variação que se mova como ela (mais de 80% igual)
  não tem outra oportunidade. Cada consulta baixa a confiança em *todos* os resultados, em todos os
  mercados reais.
- Um mercado tem direito a três consultas, e mais uma por cada 60 barras novas.
- As contas fictícias só negoceiam preços que não existiam quando a estratégia foi inventada. Uma que caia
  muito mais do que alguma vez caiu no histórico é fechada.

| Estado | O que quer dizer |
|---|---|
| Validada | Passou tudo, com 95% de confiança depois de descontar o número de consultas |
| Promissora | Portou-se bem em dados nunca vistos, mas ainda pode ser sorte. Vale a pena segui-la com dinheiro fictício |
| Ideia | Só parece boa nos dados de desenvolvimento, o que prova pouco |
| Falhou | Não se aguentou em dados nunca vistos, ou não fez melhor do que a sorte faria com tantas tentativas |
| Rejeitada | Frágil demais para merecer uma consulta, ou só uma procura a encontrou |

## O julgamento funciona?

Medido a 27 de dezembro de 2026. Primeiro em mercados inventados, onde se sabe a resposta certa, com 400
ideias em cada:

| O que lá está | Mercados | Consultas aos selados | Validadas | Promissoras |
|---|---|---|---|---|
| Puro ruído, nada para encontrar | 12 | 2 | 0 | 1 |
| Uma tendência escondida em cada símbolo | 12 | 33 | 23 | 9 |
| Um líder que vai mudando, tapado por um movimento comum a todos | 12 | 11 | 5 | 2 |

Não valida ruído, embora o ruído ainda possa chegar a "promissora" de vez em quando. Encontra bem uma
tendência. A troca de líder é mais difícil: só em quatro dos doze mercados houve alguma validada. Sem os blocos
de comparação, nos mesmos doze, nenhuma ideia chegava sequer a merecer um exame. Isso tem
um preço, porque uma procura mais larga também dá mais hipóteses à sorte: nas tendências, a versão sem eles
validava 26 estratégias e acertava nos doze mercados; esta valida 23, em nove.

Tudo isto foi medido antes de entrarem os blocos de padrões e de horário. Repetido com os 31 blocos de hoje: em
12 mercados de ruído, nada validado nem promissor; em 6 de tendência, 9 validadas, em 4 deles; em 9 de troca de
líder, 11 validadas, em 6 deles.

**Procurar outra vez.** A 29 de dezembro entrou a regra de outra procura ter de chegar ao mesmo. Foi escolhida em 64
mercados inventados e depois confirmada noutros 60, com 1600 ideias em cada. A tabela é da confirmação, e conta os
mercados em que alguma ideia foi a exame:

| O que lá está | Mercados | Sem a regra | Com a regra |
|---|---|---|---|
| Puro ruído | 32 | 5 | 2 |
| Uma tendência escondida em cada símbolo | 8 | 7 | 7 |
| Um líder que vai mudando | 20 | 19 | 17 |

Corta mais de metade do ruído e custa algumas vantagens verdadeiras. Não é uma prova: num dos dois mercados de ruído
que passaram, a ideia saiu validada, sem haver ali nada para encontrar. Subir só a barra da sorte até cortar o mesmo
ruído deixava de fora quase metade dos líderes, nos mercados em que a regra foi escolhida. E só vale a pena depois de
uma procura longa: com 400 ideias, não era melhor do que subir a barra.

Depois nos seis mercados reais a que o piloto automático recorre sozinho, já com os 31 blocos (23 fazem sentido em
barras diárias). A começar do zero, demorou cerca de 45 minutos numa máquina de 4 núcleos ocupada também com
outras medições, e depois descansou:

| Mercado, barras diárias | Ideias | Melhor pontuação | Sorte pura | Consultas aos selados |
|---|---|---|---|---|
| Ações, obrigações e ouro dos EUA | 3895 | 0,69 | 0,85 | 0 |
| Setores de ações dos EUA | 4462 | 0,80 | 0,79 | 2 |
| Grandes criptomoedas | 2312 | 1,30 | 1,51 | 0 |
| Fundos de ações por país | 4462 | 0,73 | 0,78 | 0 |
| Fundos de moedas | 3489 | 0,54 | 1,05 | 0 |
| Fundos de matérias-primas | 3441 | 0,64 | 1,01 | 0 |

Nada foi validado. Nos setores dos EUA, duas ideias bateram a sorte à tangente e foram a exame, ambas a comprar
só depois das quartas-feiras. Uma falhou. A outra ficou promissora, com 67% de confiança: em dados nunca vistos
rendeu 2% ao ano, contra 15% de comprar e manter. É para seguir com dinheiro fictício, não para confiar.

Esta corrida é de antes da regra de procurar outra vez. Com ela, nenhuma das duas teria ido a exame: em mais duas
procuras de 4462 ideias, o mais parecido que apareceu movia-se 35% como a que falhou e 40% como a promissora. Essas
duas procuras demoraram mais 12 minutos.

**Uma só corrida diz pouco.** A mesma procura, nos mesmos preços, acaba em ideias diferentes. Por isso houve quatro
procuras com os blocos de hoje e quatro com os 17 de antes. As repetições não abriram os dados selados:

| Melhor pontuação em 4 procuras (média) | 17 blocos | 31 blocos | Bateram a sorte, 17 | Bateram a sorte, 31 |
|---|---|---|---|---|
| Ações, obrigações e ouro dos EUA | 0,70 a 0,97 (0,82) | 0,69 a 1,03 (0,86) | 1 de 4 | 2 de 4 |
| Setores de ações dos EUA | 0,61 a 0,76 (0,70) | 0,79 a 0,93 (0,84) | 0 de 4 | 4 de 4 |
| Grandes criptomoedas | 1,33 a 1,43 (1,39) | 1,08 a 1,53 (1,31) | 0 de 4 | 1 de 4 |
| Fundos de ações por país | 0,70 a 0,77 (0,73) | 0,73 a 0,92 (0,85) | 0 de 4 | 3 de 4 |
| Fundos de moedas | 0,50 a 0,70 (0,60) | 0,48 a 0,87 (0,63) | 0 de 4 | 0 de 4 |
| Fundos de matérias-primas | 0,63 a 0,83 (0,72) | 0,64 a 0,94 (0,82) | 0 de 4 | 0 de 4 |

As pontuações subiram nos fundos de ações por setor e por país. Não dá para dizer que foi por causa dos blocos
novos: nos setores, a melhor ideia de três das quatro procuras só usa blocos que já existiam. Em moedas e
matérias-primas continua a não haver nada. E são pontuações nos dados de desenvolvimento, onde é fácil parecer
bom: não provam que alguma ideia ganhe dinheiro.

Passar a barra da sorte também depende, em parte, do acaso da procura. Começar do zero várias vezes até uma ideia
passar seria enganares-te a ti próprio. A regra de procurar outra vez faz o contrário: a primeira tem de passar
sozinha, e as outras só a podem travar.

A versão sem os blocos de comparação, no mesmo dia, abriu os dados selados quatro vezes. Em cripto, duas ideias
falharam e uma ficou promissora. Nos setores dos EUA validou uma: comprar um setor em subida no dia em que fecha
perto do mínimo, e sair em três dias. Em dados nunca vistos rendeu 3% ao ano, contra 15% de comprar e manter, com
quedas muito menores. Bateu a sorte à tangente, 0,79 contra 0,77. Em três das quatro procuras com os 31 blocos, a
melhor ideia nos setores é parente dessa: comprar o que é forte há seis meses ou um ano e ficou para trás nas
últimas semanas. É a regra a que mais procuras separadas voltam, e nenhuma dessas três foi a exame.

Esta cautela tem razão de ser. A primeira versão não tinha teste da sorte, e gastou 14 consultas em ETF
americanos e criptomoedas. As ideias que examinou pontuavam tipicamente 1,12 no desenvolvimento e 0,05 em
dados nunca vistos, e nenhuma foi validada. Conta com isso: regras simples em mercados conhecidos raramente
se aguentam, e uma ferramenta que dissesse o contrário é que seria de desconfiar.

## Limites a conhecer

- Os testes no passado são estimativas. As ordens são executadas na abertura da barra seguinte, mais um
  custo fixo (0,03% por ordem no Yahoo, 0,12% na Binance; define o teu com `--cost-bps`). Na vida real pode
  ser pior.
- O capital é dividido em partes iguais pelos símbolos do mercado. Uma estratégia que só tem um de seis
  usa um sexto do dinheiro, e o resto fica parado.
- As posições podem ter frações, o dinheiro parado não rende, e não há alavancagem.
- Os símbolos que escolhes hoje são os que sobreviveram, o que favorece qualquer teste no passado.
- Os dados selados protegem da sorte, não de os mercados mudarem. Segue uma estratégia com dinheiro
  fictício antes de confiares nela. Nada disto é aconselhamento financeiro.
- O teste da sorte mede a procura, não o futuro. Uma estratégia pode bater a sorte e deixar de funcionar.
- É o navegador que passa a voz a texto no botão Falar. Alguns, como o Chrome, enviam a gravação para um
  serviço próprio na internet. O que escreves fica no teu computador, a não ser que fales através do Claude.
- O Claude leu sobre o comportamento passado dos mercados, incluindo o período selado. Uma estratégia que
  lhe peças para imaginar pode passar o exame só por isso, por isso confia apenas na conta fictícia dela. A
  procura do piloto automático nunca vê esse período.
- O Claude pode perceber-te mal, ou a um resultado. As páginas da aplicação mostram os números em si.
- Os dados públicos do Yahoo e da Binance são gratuitos e não oficiais, e podem mudar ou bloquear o acesso.
- O que uma versão anterior escreveu em inglês no diário e na conversa fica como estava.

## Código

O código, os comentários e as instruções dadas ao Claude estão em inglês. Os textos da aplicação estão em
português, no sítio onde são usados, e os nomes que se repetem estão em `tradebrain/words.py`.

| Ficheiro | Função |
|---|---|
| `tradebrain/strategy.py` | A linguagem das estratégias: blocos, validação, descrições em português corrente |
| `tradebrain/backtest.py` | O motor de testes, com regras de execução pessimistas |
| `tradebrain/evaluate.py` | Pontuação, verificações de robustez, dados selados, desconto pela sorte |
| `tradebrain/brain.py` | Inventar, aprender, e o ciclo de pesquisa |
| `tradebrain/luck.py` | Os mercados de cara ou coroa que mostram o que a sorte consegue |
| `tradebrain/again.py` | As procuras repetidas do zero, para ver se voltam a chegar à mesma ideia |
| `tradebrain/autopilot.py` | Decidir o que fazer a seguir, fazê-lo, e o resumo |
| `tradebrain/assistant.py` | Perceber o que dizes, sem o Claude |
| `tradebrain/claude.py` | Falar através do Claude: o que lhe é dito, e as ferramentas que pode usar |
| `tradebrain/words.py` | Nomes, números e plurais em português |
| `tradebrain/memory.py` | A memória, em SQLite |
| `tradebrain/workspace.py` | Mercados, relatórios das estratégias, contas fictícias |
| `tradebrain/data.py`, `indicators.py` | Preços e indicadores |
| `tradebrain/server.py`, `web/index.html`, `cli.py` | A aplicação no navegador e a linha de comandos |

Para ensinares um bloco novo ao cérebro, junta um `Block` à lista em `strategy.py`. Corre os testes com
`pip install -e ".[dev]" && pytest`.
