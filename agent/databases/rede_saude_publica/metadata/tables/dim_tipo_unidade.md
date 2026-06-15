# Tabela: saude_publica.dim_tipo_unidade

## Descrição
Tabela dimensão contendo a classificação das unidades de saúde, o nível de atenção associado e a indicação de existência de leitos.

## Regras de Negócio
- `possui_leitos = true` identifica tipos hospitalares aptos a aparecer em `fato_internacao` e `fato_leito_dia`.

## Colunas

| Coluna | Tipo | Descrição |
|--------|------|-------------|
| tipo_unidade_id | int4 | **PK**. Identificador do tipo de unidade de saúde. |
| nome_tipo_unidade | text | Nome do tipo de unidade.<br>**Valores:** `UBS`, `UPA 24h`, `Hospital Geral`, `Hospital Materno Infantil`, `Centro de Vacinacao`. |
| nivel_atencao | text | Nível assistencial principal do tipo de unidade.<br>**Valores:** `Atencao Primaria`, `Urgencia e Emergencia`, `Atencao Hospitalar`, `Vigilancia em Saude`. |
| possui_leitos | bool | Indica se o tipo de unidade opera leitos hospitalares. |

## Relacionamentos
- Referenciado por `dim_unidade_saude.tipo_unidade_id`
