# Tabela: saude_publica.dim_especialidade

## Descrição
Tabela dimensão contendo as especialidades clínicas e multiprofissionais disponíveis na rede.

## Colunas

| Coluna | Tipo | Descrição |
|--------|------|-------------|
| especialidade_id | int4 | **PK**. Identificador único da especialidade. |
| nome_especialidade | text | Nome da especialidade profissional. |
| area_clinica | text | Macroárea assistencial da especialidade.<br>**Valores encontrados:** `Clinica`, `Saude da Mulher`, `Cirurgia`, `Atencao Primaria`, `Multiprofissional`. |
| exige_residencia | bool | Indica se a especialidade exige residência na modelagem sintética. |

## Relacionamentos
- Referenciado por `dim_profissional.especialidade_id`
