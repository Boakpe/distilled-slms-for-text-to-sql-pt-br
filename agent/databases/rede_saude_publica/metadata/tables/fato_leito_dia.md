# Tabela: saude_publica.fato_leito_dia

## Descrição
Tabela fato registrando a fotografia diária de leitos por unidade hospitalar e tipo de leito.

## Regras de Negócio
- Esta tabela tem granularidade diária por `unidade_id`, `leito_tipo_id` e `data_referencia`.
- A taxa de ocupação real deve descontar leitos bloqueados: `leitos_ocupados / NULLIF(leitos_operacionais - leitos_bloqueados, 0)`.

## Colunas

| Coluna | Tipo | Descrição |
|--------|------|-------------|
| leito_dia_id | int8 | **PK**. Identificador único da fotografia diária de leitos. |
| unidade_id | int4 | FK para `dim_unidade_saude.unidade_id`. Unidade hospitalar observada. |
| leito_tipo_id | int4 | FK para `dim_leito_tipo.leito_tipo_id`. Tipo de leito monitorado. |
| data_referencia | date | Data da posição diária de leitos. |
| leitos_operacionais | int4 | Quantidade de leitos operacionais no dia. |
| leitos_ocupados | int4 | Quantidade de leitos ocupados no dia. |
| leitos_bloqueados | int4 | Quantidade de leitos temporariamente indisponíveis no dia. |

## Relacionamentos
- `unidade_id` → `dim_unidade_saude.unidade_id`
- `leito_tipo_id` → `dim_leito_tipo.leito_tipo_id`

## Notas
- A tabela funciona como snapshot e não como evento. Para séries temporais, agregue por `data_referencia`.
