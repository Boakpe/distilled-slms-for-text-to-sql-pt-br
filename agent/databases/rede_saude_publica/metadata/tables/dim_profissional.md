# Tabela: saude_publica.dim_profissional

## Descrição
Tabela dimensão contendo os profissionais da rede, vinculados a uma unidade específica e a uma especialidade.

## Regras de Negócio
- `ativo = true` identifica profissionais ativos.
- Cada profissional pertence a uma única unidade e a uma única especialidade na base sintética.

## Colunas

| Coluna | Tipo | Descrição |
|--------|------|-------------|
| profissional_id | int4 | **PK**. Identificador único do profissional. |
| unidade_id | int4 | FK para `dim_unidade_saude.unidade_id`. Unidade em que o profissional está lotado. |
| especialidade_id | int4 | FK para `dim_especialidade.especialidade_id`. Especialidade principal do profissional. |
| nome_profissional | text | Nome sintético do profissional. |
| conselho_sigla | text | Sigla do conselho profissional.<br>**Valores:** `CRM`, `COREN`. |
| uf_conselho | char(2) | UF do conselho profissional do registro. |
| carga_horaria_semanal | int4 | Carga horária semanal contratada, em horas.<br>**Valores encontrados:** `20`, `30`, `40`. |
| vinculo | text | Tipo de vínculo do profissional com a rede.<br>**Valores:** `estatutario`, `clt`, `residencia`, `terceirizado`. |
| ativo | bool | Indica se o profissional está ativo. |
| data_admissao | date | Data de admissão do profissional na unidade. |

## Relacionamentos
- `unidade_id` → `dim_unidade_saude.unidade_id`
- `especialidade_id` → `dim_especialidade.especialidade_id`
- Referenciado por `fato_atendimento.profissional_id`
