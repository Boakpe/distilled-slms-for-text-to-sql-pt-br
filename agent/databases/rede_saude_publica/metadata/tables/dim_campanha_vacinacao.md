# Tabela: saude_publica.dim_campanha_vacinacao

## Descrição
Tabela dimensão contendo as campanhas de vacinação, com imunizante, público-alvo e período de vigência.

## Regras de Negócio
- Campanhas de influenza aparecem explicitamente nesta dimensão e devem ser filtradas quando a pergunta pedir vacinação contra influenza.
- O período oficial da campanha é delimitado por `data_inicio` e `data_fim`.

## Colunas

| Coluna | Tipo | Descrição |
|--------|------|-------------|
| campanha_id | int4 | **PK**. Identificador único da campanha de vacinação. |
| nome_campanha | text | Nome da campanha. |
| imunizante | text | Imunizante principal aplicado na campanha. |
| publico_alvo | text | Público-alvo prioritário da campanha. |
| data_inicio | date | Data de início da campanha. |
| data_fim | date | Data de encerramento da campanha. |

## Relacionamentos
- Referenciado por `fato_vacinacao.campanha_id`

## Notas
- No conjunto sintético há campanhas de influenza, multivacinação infantil e reforço de COVID, cada uma com períodos distintos.
