# Tabela: saude_publica.fato_atendimento_procedimento

## Descrição
Tabela bridge vinculando atendimentos aos procedimentos realizados, com quantidade, valor unitário, desconto governamental e resultado.

## Regras de Negócio
- Use esta tabela apenas quando a pergunta exigir procedimentos; nem todo atendimento em `fato_atendimento` possui registro aqui.
- Um mesmo `atendimento_id` pode aparecer em várias linhas, uma por procedimento realizado.

## Colunas

| Coluna | Tipo | Descrição |
|--------|------|-------------|
| atendimento_procedimento_id | int4 | **PK**. Identificador único da linha de procedimento. |
| atendimento_id | int4 | FK para `fato_atendimento.atendimento_id`. Atendimento ao qual o procedimento pertence. |
| procedimento_id | int4 | FK para `dim_procedimento.procedimento_id`. Procedimento realizado. |
| quantidade | int4 | Quantidade executada do procedimento na linha. |
| valor_unitario | numeric(10, 2) | Valor unitário cobrado pelo procedimento em reais sintéticos. |
| desconto_governo_pct | numeric(5, 2) | Percentual de desconto governamental aplicado sobre a linha do procedimento. |
| resultado | text | Resultado resumido da execução do procedimento.<br>**Valores encontrados:** `concluido`, `estabilizado`, `complementar`. |

## Relacionamentos
- `atendimento_id` → `fato_atendimento.atendimento_id`
- `procedimento_id` → `dim_procedimento.procedimento_id`

## Notas
- Para valor bruto do procedimento, use `valor_unitario * quantidade`. Se a pergunta pedir valor líquido, aplique o desconto de `desconto_governo_pct`.
