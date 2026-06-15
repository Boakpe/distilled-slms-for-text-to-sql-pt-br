# Tabela: saude_publica.dim_leito_tipo

## Descrição
Tabela dimensão contendo os tipos de leito hospitalar monitorados na rede.

## Colunas

| Coluna | Tipo | Descrição |
|--------|------|-------------|
| leito_tipo_id | int4 | **PK**. Identificador único do tipo de leito. |
| nome_leito_tipo | text | Nome do tipo de leito. |
| classificacao | text | Classificação assistencial do leito.<br>**Valores:** `Clinico`, `Cirurgico`, `Pediatrico`, `UTI`. |
| uti | bool | Indica se o tipo de leito pertence a uma UTI. |

## Relacionamentos
- Referenciado por `fato_internacao.leito_tipo_id`
- Referenciado por `fato_leito_dia.leito_tipo_id`
