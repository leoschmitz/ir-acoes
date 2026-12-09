# ir-acoes

This is my personal tax calculator for stocks. It only makes sense for **residents of Brazil**. 

# 🚧 Calculadora de imposto de renda (ações) 🚧

Scripts para ajudar no cálculo do Imposto de Renda.

**Use-os por sua conta e risco** 😆

## Passos

É utilizada a linguagem Python 3.10 e os SO alvo é o Ubuntu

- extrato da B3 (site) necessário
  - entrar em negociações
  - filtrar por primeiro dia 01/Jan a 31/Dez
  - filtrar por compra e venda de ações
  - exportar em formato Excel
  - mover o arquivo para a pasta raiz do projeto
- preencher as posições anteriores em 'posicoes-iniciais.json', se você entrou no ano comprado
Exemplo:
```
{
  "PETR4": {
      "total": 30151.21,
      "quantidade": 1000
  },
  "ITUB4": {
      "total": 6336,
      "quantidade": 300
  }
}
```
- `total` (custo total) e `quantidade` são obrigatórios; `preco-medio` é opcional, mas se
  existir precisa bater com `total / quantidade` (o arquivo `posicoes-finais.ANO.json` gerado
  pelo script pode ser usado como `posicoes-iniciais.json` do ano seguinte)
- caso você não possua nenhuma ação no ano anterior, apenas deixe o **JSON vazio**
- informar eventos corporativos do ano em `eventos.json` (opcional, veja abaixo)
- criar um novo venv
- pip install -r requirements.txt
- `python run.py` (ou `python run.py --prejuizo-anterior 1500.00` para informar o prejuízo a
  compensar de anos anteriores)

## Eventos corporativos (`eventos.json`)

O extrato de negociações da B3 não traz desdobramentos, grupamentos, bonificações nem troca
de código. Sem eles o preço médio fica errado. Informe-os em `eventos.json` (lista; cada
execução usa apenas os eventos do ano da planilha, então o arquivo pode acumular anos).
Use a **data ex**. `observacao` é livre; outros campos desconhecidos são ignorados
com um aviso (confira a grafia, ex.: `historico-ajustado`).

```
[
  {"tipo": "desdobramento", "data": "2024-04-16", "codigo": "ACAO3", "fator": 2},
  {"tipo": "grupamento", "data": "2025-01-10", "codigo": "ACAO4", "fator": 0.1},
  {"tipo": "desdobramento", "data": "2025-04-15", "codigo": "ACAO5", "fator": 2,
   "historico-ajustado": true},
  {"tipo": "bonificacao", "data": "2024-04-30", "codigo": "ACAO6", "percentual": 10,
   "custo-unitario": 5.00},
  {"tipo": "bonificacao", "data": "2024-04-30", "codigo": "ACAO6", "quantidade": 30,
   "custo-unitario": 5.00},
  {"tipo": "leilao-fracao", "data": "2024-06-10", "codigo": "ACAO6", "quantidade": 0.5,
   "valor": 5.00},
  {"tipo": "mudanca-codigo", "data": "2025-12-22", "codigo": "ACAO7", "novo-codigo": "ACAO3"}
]
```

- `fator`: novas ações por ação antiga (1:2 → 2; 10:1 → 0.1). O custo total não muda.
- `historico-ajustado`: use quando a planilha da B3 já mostra as negociações anteriores ao
  evento com quantidade/preço ajustados (a B3 às vezes faz isso em extratos baixados depois do
  evento). Aí só a posição inicial é ajustada. Use `true`/`false` (sem aspas).
- `bonificacao`: `percentual` (sobre a posição na data ex, frações incluídas) ou `quantidade`;
  `custo-unitario` é o valor atribuído pela empresa por ação.
- `leilao-fracao`: venda das frações (conta como alienação no mês).
- `mudanca-codigo` para um código que você já tem (ex.: PN convertida em ON): as posições
  são somadas, com um único custo médio.
- O script avisa quando o preço varia mais de 25% entre negociações de uma ação mantida em
  carteira: pode ser um evento faltando.

## O que o relatório faz

- Preço médio ponderado, processando as operações em ordem cronológica (pode haver compra e
  venda no mesmo mês). Usa a coluna "Valor" da B3 como valor da operação.
- Isenção de R$ 20.000,00: considera o total vendido **de todas as ações** no mês.
- Rendimentos isentos (código 20): lucro líquido dos meses isentos.
- Renda Variável: nos meses isentos, só prejuízos; nos tributáveis, o resultado do mês, com
  compensação de prejuízo, IR de 15%, IRRF (0,005%) e DARF 6015 estimado.

## Limitações

- Day trade (compra e venda da mesma ação no mesmo dia) não é suportado: o script para.
- Custos (corretagem, emolumentos, taxa de liquidação) não estão no extrato e não entram no
  preço médio.
- Não diferencia ações de units/FIIs/ETFs: filtre só ações no extrato da B3 e confirme a
  regra de isenção para units.
- Dividendos, JCP e restituições de capital em dinheiro não são tratados.
