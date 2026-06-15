# Tabela: saude_publica.dim_procedimento

## Descrição
Tabela dimensão contendo o catálogo de procedimentos assistenciais, com código SIGTAP, complexidade e custo de referência.

## Regras de Negócio
- `exige_internacao = true` identifica procedimentos tipicamente associados a atendimento hospitalar ou internação.

## Colunas

| Coluna | Tipo | Descrição |
|--------|------|-------------|
| procedimento_id | int4 | **PK**. Identificador único do procedimento. |
| codigo_sigtap | text | Código SIGTAP sintético do procedimento. **UNIQUE**. |
| nome_procedimento | text | Nome do procedimento assistencial. |
| complexidade | text | Nível de complexidade do procedimento.<br>**Valores:** `Baixa`, `Media`, `Alta`. |
| area_assistencial | text | Área assistencial predominante do procedimento.<br>**Valores encontrados:** `Ambulatorial`, `Diagnostico`, `Cardiologia`, `Obstetricia`, `Cirurgia`, `Imunizacao`, `Enfermagem`. |
| custo_referencia | numeric(10, 2) | Valor de referência do procedimento em reais sintéticos. |
| exige_internacao | bool | Indica se o procedimento costuma exigir internação. |

## Relacionamentos
- Referenciado por `fato_atendimento_procedimento.procedimento_id`
