# Tabela: saude_publica.fato_estoque_medicamento

## Descrição
Tabela fato registrando posições temporais de estoque por unidade, medicamento, fornecedor e data.

## Regras de Negócio
- A tabela é temporal e representa uma posição de estoque por `unidade_id`, `medicamento_id` e `data_posicao`.
- Estoque crítico ocorre quando `quantidade_disponivel < estoque_minimo`.
- A posição mais recente deve ser obtida pela maior `data_posicao`.

## Colunas

| Coluna | Tipo | Descrição |
|--------|------|-------------|
| estoque_id | int8 | **PK**. Identificador único da posição de estoque. |
| unidade_id | int4 | FK para `dim_unidade_saude.unidade_id`. Unidade dona do estoque. |
| medicamento_id | int4 | FK para `dim_medicamento.medicamento_id`. Medicamento ou imunizante monitorado. |
| fornecedor_id | int4 | FK para `dim_fornecedor.fornecedor_id`. Fornecedor associado à posição de estoque. |
| data_posicao | date | Data da posição de estoque. |
| quantidade_disponivel | int4 | Quantidade disponível para uso ou dispensação. |
| estoque_minimo | int4 | Quantidade mínima esperada para o item. |
| quantidade_vencida | int4 | Quantidade vencida na posição de estoque. |
| valor_unitario | numeric(10, 2) | Valor unitário do item em reais sintéticos. |
| lote | text | Identificador textual do lote.<br>Formato observado: `LAAAAMM-UU-MM` (ex.: `L202503-01-06`). |

## Relacionamentos
- `unidade_id` → `dim_unidade_saude.unidade_id`
- `medicamento_id` → `dim_medicamento.medicamento_id`
- `fornecedor_id` → `dim_fornecedor.fornecedor_id`

## Notas
- O fornecedor pode variar entre posições do mesmo medicamento ao longo do tempo.
