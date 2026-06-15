# Tabela: saude_publica.fato_internacao

## Descrição
Tabela fato registrando internações hospitalares, com datas de admissão e alta, diagnóstico principal, desfecho e custo.

## Regras de Negócio
- `data_alta IS NULL` indica internação em andamento.
- O tempo de permanência deve ser calculado como `data_alta - data_admissao`, excluindo internações ainda abertas quando a pergunta pedir médias ou medianas.

## Colunas

| Coluna | Tipo | Descrição |
|--------|------|-------------|
| internacao_id | int4 | **PK**. Identificador único da internação. |
| paciente_id | int4 | FK para `dim_paciente.paciente_id`. Paciente internado. |
| unidade_id | int4 | FK para `dim_unidade_saude.unidade_id`. Unidade hospitalar da internação. |
| leito_tipo_id | int4 | FK para `dim_leito_tipo.leito_tipo_id`. Tipo de leito utilizado. |
| data_admissao | timestamp | Data e hora de admissão da internação. |
| data_alta | timestamp | Data e hora de alta da internação. Pode ser nula para internação em andamento. |
| diagnostico_principal | text | Diagnóstico principal registrado para a internação. |
| carater_internacao | text | Caráter assistencial da internação.<br>**Valores:** `eletiva`, `urgencia`. |
| desfecho | text | Situação final ou atual da internação.<br>**Valores:** `alta`, `transferido`, `obito`, `em_andamento`. |
| custo_total | numeric(12, 2) | Custo total da internação em reais sintéticos. |

## Relacionamentos
- `paciente_id` → `dim_paciente.paciente_id`
- `unidade_id` → `dim_unidade_saude.unidade_id`
- `leito_tipo_id` → `dim_leito_tipo.leito_tipo_id`

## Notas
- As internações se concentram em unidades hospitalares e não devem ser combinadas com tipos de unidade sem leitos.
