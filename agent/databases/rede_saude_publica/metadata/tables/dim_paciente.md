# Tabela: saude_publica.dim_paciente

## Descrição
Tabela dimensão contendo os pacientes sintéticos da rede, com município de residência, faixa de renda e marcadores clínicos simples.

## Regras de Negócio
- A idade do paciente deve ser derivada de `data_nascimento`.
- Os campos `hipertenso`, `diabetico` e `asmatico` são marcadores binários úteis para recortes clínicos, mas não substituem diagnóstico longitudinal.

## Colunas

| Coluna | Tipo | Descrição |
|--------|------|-------------|
| paciente_id | int4 | **PK**. Identificador único do paciente. |
| sexo | char(1) | Sexo registrado do paciente.<br>**Valores:** `F`, `M`. |
| data_nascimento | date | Data de nascimento do paciente. |
| cod_municipio_residencia | int4 | FK para `dim_municipio.cod_municipio`. Município de residência. |
| faixa_renda | text | Faixa de renda sintética do paciente.<br>**Valores:** `Baixa`, `Media`, `Alta`. |
| hipertenso | bool | Indica se o paciente tem marcador de hipertensão. |
| diabetico | bool | Indica se o paciente tem marcador de diabetes. |
| asmatico | bool | Indica se o paciente tem marcador de asma. |

## Relacionamentos
- `cod_municipio_residencia` → `dim_municipio.cod_municipio`
- Referenciado por `fato_atendimento.paciente_id`
- Referenciado por `fato_internacao.paciente_id`
- Referenciado por `fato_vacinacao.paciente_id`
