# Tabela: saude_publica.fato_vacinacao

## Descrição
Tabela fato registrando aplicações de doses por paciente, unidade e campanha de vacinação.

## Regras de Negócio
- Cada linha representa uma aplicação registrada, não uma cobertura vacinal consolidada.
- Quando a pergunta pedir influenza, filtre as campanhas corretas em `dim_campanha_vacinacao`.
- `status_registro = 'digitada_tardia'` indica lançamento tardio do registro, não ausência de aplicação.

## Colunas

| Coluna | Tipo | Descrição |
|--------|------|-------------|
| vacinacao_id | int4 | **PK**. Identificador único da aplicação registrada. |
| paciente_id | int4 | FK para `dim_paciente.paciente_id`. Paciente vacinado. |
| unidade_id | int4 | FK para `dim_unidade_saude.unidade_id`. Unidade onde a aplicação ocorreu. |
| campanha_id | int4 | FK para `dim_campanha_vacinacao.campanha_id`. Campanha associada à dose. |
| data_aplicacao | date | Data da aplicação da dose. |
| dose | text | Tipo de dose registrada.<br>**Valores encontrados:** `dose unica`, `D1`, `D2`, `reforco`. |
| fabricante | text | Fabricante ou origem do imunizante.<br>**Valores encontrados:** `Butantan`, `Fiocruz`, `Ministerio da Saude`, `Pfizer`, `Moderna`. |
| status_registro | text | Situação do registro da aplicação.<br>**Valores:** `aplicada`, `digitada_tardia`. |
| grupo_prioritario | text | Grupo prioritário associado ao registro.<br>**Valores encontrados:** `idosos`, `gestantes`, `grupos_prioritarios`, `criancas`, `escolares`, `puericultura`, `cronicos`, `adultos`. |
| reacao_adversa | bool | Indica se houve reação adversa associada à aplicação. |

## Relacionamentos
- `paciente_id` → `dim_paciente.paciente_id`
- `unidade_id` → `dim_unidade_saude.unidade_id`
- `campanha_id` → `dim_campanha_vacinacao.campanha_id`

## Notas
- As vacinações do banco são registradas em UBS e centros de vacinação, não em toda a rede assistencial.
