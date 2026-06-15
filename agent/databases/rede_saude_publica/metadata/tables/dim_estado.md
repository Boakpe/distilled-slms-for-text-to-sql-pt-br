# Tabela: saude_publica.dim_estado

## Descrição
Tabela dimensão contendo informações sobre os estados da rede de saúde, com código UF, sigla, nome e macro-região.

## Colunas

| Coluna | Tipo | Descrição |
|--------|------|-------------|
| cod_uf | int4 | **PK**. Código da Unidade da Federação. |
| sigla_uf | char(2) | Sigla de duas letras do estado. **UNIQUE**. |
| nome_estado | text | Nome completo do estado. |
| macro_regiao | text | Macro-região brasileira à qual o estado pertence.<br>**Valores:** `Nordeste`, `Sudeste`, `Sul`. |

## Relacionamentos
- Referenciado por `dim_regiao_saude.cod_uf`
- Referenciado por `dim_municipio.cod_uf`
