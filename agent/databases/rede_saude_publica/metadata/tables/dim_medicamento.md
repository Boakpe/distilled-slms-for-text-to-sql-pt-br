# Tabela: saude_publica.dim_medicamento

## Descrição
Tabela dimensão contendo o catálogo de medicamentos e imunizantes controlados no estoque da rede.

## Colunas

| Coluna | Tipo | Descrição |
|--------|------|-------------|
| medicamento_id | int4 | **PK**. Identificador único do medicamento. |
| nome_medicamento | text | Nome comercial ou descritivo do medicamento/imunizante. |
| classe_terapeutica | text | Classe terapêutica principal do item.<br>**Valores encontrados:** `Antibiotico`, `Anti-hipertensivo`, `Antidiabetico`, `Analgésico`, `Imunobiologico`, `Gastroprotetor`, `Anticoagulante`, `Respiratorio`. |
| controlado | bool | Indica se o item é controlado. |
| temperatura_controlada | bool | Indica se o item exige cadeia de temperatura controlada. |
| unidade_medida | text | Unidade de dispensação ou armazenamento.<br>**Valores encontrados:** `capsula`, `comprimido`, `frasco`, `ampola`, `dose`. |

## Relacionamentos
- Referenciado por `fato_estoque_medicamento.medicamento_id`

## Notas
- A dimensão mistura medicamentos tradicionais e imunizantes, por isso a classe `Imunobiologico` aparece ao lado de classes terapêuticas convencionais.
