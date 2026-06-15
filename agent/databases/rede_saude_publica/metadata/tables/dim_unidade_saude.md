# Tabela: saude_publica.dim_unidade_saude

## Descrição
Tabela dimensão contendo o cadastro das unidades de saúde, com tipo, município, esfera administrativa, data de inauguração e coordenadas.

## Regras de Negócio
- `ativa = true` identifica unidades em operação.
- O papel assistencial da unidade deve ser interpretado via `tipo_unidade_id` e `dim_tipo_unidade`.

## Colunas

| Coluna | Tipo | Descrição |
|--------|------|-------------|
| unidade_id | int4 | **PK**. Identificador único da unidade de saúde. |
| tipo_unidade_id | int4 | FK para `dim_tipo_unidade.tipo_unidade_id`. Tipo da unidade. |
| cod_municipio | int4 | FK para `dim_municipio.cod_municipio`. Município da unidade. |
| cnes | text | Código CNES sintético da unidade. **UNIQUE**. Formato: `CNES` + 7 dígitos (ex.: `CNES0000001`). |
| nome_unidade | text | Nome completo da unidade de saúde. |
| esfera_administrativa | text | Esfera administrativa responsável pela unidade.<br>**Valores:** `Municipal`, `Estadual`. |
| data_inauguracao | date | Data de inauguração da unidade. |
| ativa | bool | Indica se a unidade está ativa na rede. |
| latitude | numeric(9, 6) | Latitude da unidade em graus decimais. |
| longitude | numeric(9, 6) | Longitude da unidade em graus decimais. |

## Relacionamentos
- `tipo_unidade_id` → `dim_tipo_unidade.tipo_unidade_id`
- `cod_municipio` → `dim_municipio.cod_municipio`
- Referenciado por `dim_profissional.unidade_id`
- Referenciado por `fato_atendimento.unidade_id`
- Referenciado por `fato_internacao.unidade_id`
- Referenciado por `fato_leito_dia.unidade_id`
- Referenciado por `fato_estoque_medicamento.unidade_id`
- Referenciado por `fato_vacinacao.unidade_id`

## Notas
- A tabela não possui geometria; as análises espaciais precisam usar `latitude` e `longitude`.
