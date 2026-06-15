# Tabela: saude_publica.dim_municipio

## Descrição
Tabela dimensão contendo os municípios da rede, com população estimada, porte populacional, IDHM sintético e vínculo à região de saúde.

## Regras de Negócio
- `populacao_estimada` é o denominador padrão para taxas por habitante, por 10 mil habitantes e por 100 mil habitantes.
- Há municípios com o mesmo nome em estados diferentes; quando a pergunta usar nome de município, combine-o com `cod_uf`, `sigla_uf` ou `nome_estado`.

## Colunas

| Coluna | Tipo | Descrição |
|--------|------|-------------|
| cod_municipio | int4 | **PK**. Código do município no banco sintético. |
| cod_uf | int4 | FK para `dim_estado.cod_uf`. Estado do município. |
| regiao_saude_id | int4 | FK para `dim_regiao_saude.regiao_saude_id`. Região de saúde à qual o município pertence. |
| nome_municipio | text | Nome do município. |
| populacao_estimada | int4 | População estimada usada como denominador em indicadores populacionais. |
| porte_populacional | text | Faixa sintética de porte do município.<br>**Valores:** `Grande`, `Medio`, `Pequeno`. |
| idhm | numeric(4, 3) | Índice de Desenvolvimento Humano Municipal sintético. |

## Relacionamentos
- `cod_uf` → `dim_estado.cod_uf`
- `regiao_saude_id` → `dim_regiao_saude.regiao_saude_id`
- Referenciado por `dim_unidade_saude.cod_municipio`
- Referenciado por `dim_paciente.cod_municipio_residencia`
