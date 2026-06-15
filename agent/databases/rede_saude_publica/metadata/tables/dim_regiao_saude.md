# Tabela: saude_publica.dim_regiao_saude

## Descrição
Tabela dimensão contendo as regiões de saúde da rede, vinculadas ao estado e identificadas por município-sede e modelo de gestão.

## Colunas

| Coluna | Tipo | Descrição |
|--------|------|-------------|
| regiao_saude_id | int4 | **PK**. Identificador único da região de saúde. |
| cod_uf | int4 | FK para `dim_estado.cod_uf`. Estado ao qual a região de saúde pertence. |
| nome_regiao_saude | text | Nome da região de saúde. |
| sede_municipal | text | Nome do município-sede da região. |
| modelo_gestao | text | Arranjo de governança da região de saúde.<br>**Valores:** `Estadual`, `Regionalizada`, `Municipalizada`. |

## Relacionamentos
- `cod_uf` → `dim_estado.cod_uf`
- Referenciado por `dim_municipio.regiao_saude_id`

## Notas
- `sede_municipal` armazena apenas o nome do município-sede; para associá-lo a `dim_municipio`, combine o nome com `cod_uf` quando necessário.
