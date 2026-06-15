# Relacionamentos do Schema saude_publica

## Hierarquia Geográfica
```
dim_estado (cod_uf)
  ├── dim_regiao_saude.cod_uf → dim_estado.cod_uf
  └── dim_municipio.cod_uf → dim_estado.cod_uf

dim_regiao_saude (regiao_saude_id)
  └── dim_municipio.regiao_saude_id → dim_regiao_saude.regiao_saude_id

dim_municipio (cod_municipio)
  ├── dim_unidade_saude.cod_municipio → dim_municipio.cod_municipio
  └── dim_paciente.cod_municipio_residencia → dim_municipio.cod_municipio
```

## Rede Assistencial como Hub Central
```
dim_tipo_unidade (tipo_unidade_id)
  └── dim_unidade_saude.tipo_unidade_id → dim_tipo_unidade.tipo_unidade_id

dim_unidade_saude (unidade_id)
  ├── dim_profissional.unidade_id
  ├── fato_atendimento.unidade_id
  ├── fato_internacao.unidade_id
  ├── fato_leito_dia.unidade_id
  ├── fato_estoque_medicamento.unidade_id
  └── fato_vacinacao.unidade_id
```

## Pessoas, Especialidades e Produção Assistencial
```
dim_especialidade (especialidade_id)
  └── dim_profissional.especialidade_id → dim_especialidade.especialidade_id

dim_profissional (profissional_id)
  └── fato_atendimento.profissional_id → dim_profissional.profissional_id

dim_paciente (paciente_id)
  ├── fato_atendimento.paciente_id → dim_paciente.paciente_id
  ├── fato_internacao.paciente_id → dim_paciente.paciente_id
  └── fato_vacinacao.paciente_id → dim_paciente.paciente_id

fato_atendimento (atendimento_id)
  └── fato_atendimento_procedimento.atendimento_id → fato_atendimento.atendimento_id

dim_procedimento (procedimento_id)
  └── fato_atendimento_procedimento.procedimento_id → dim_procedimento.procedimento_id
```

## Internação, Leitos, Estoque e Vacinação
```
dim_leito_tipo (leito_tipo_id)
  ├── fato_internacao.leito_tipo_id → dim_leito_tipo.leito_tipo_id
  └── fato_leito_dia.leito_tipo_id → dim_leito_tipo.leito_tipo_id

dim_medicamento (medicamento_id)
  └── fato_estoque_medicamento.medicamento_id → dim_medicamento.medicamento_id

dim_fornecedor (fornecedor_id)
  └── fato_estoque_medicamento.fornecedor_id → dim_fornecedor.fornecedor_id

dim_campanha_vacinacao (campanha_id)
  └── fato_vacinacao.campanha_id → dim_campanha_vacinacao.campanha_id
```

## Lista Completa de FK Constraints

| Tabela Origem | Coluna | Tabela Destino | Coluna Destino |
|---------------|--------|----------------|----------------|
| dim_regiao_saude | cod_uf | dim_estado | cod_uf |
| dim_municipio | cod_uf | dim_estado | cod_uf |
| dim_municipio | regiao_saude_id | dim_regiao_saude | regiao_saude_id |
| dim_unidade_saude | tipo_unidade_id | dim_tipo_unidade | tipo_unidade_id |
| dim_unidade_saude | cod_municipio | dim_municipio | cod_municipio |
| dim_profissional | unidade_id | dim_unidade_saude | unidade_id |
| dim_profissional | especialidade_id | dim_especialidade | especialidade_id |
| dim_paciente | cod_municipio_residencia | dim_municipio | cod_municipio |
| fato_atendimento | paciente_id | dim_paciente | paciente_id |
| fato_atendimento | unidade_id | dim_unidade_saude | unidade_id |
| fato_atendimento | profissional_id | dim_profissional | profissional_id |
| fato_atendimento_procedimento | atendimento_id | fato_atendimento | atendimento_id |
| fato_atendimento_procedimento | procedimento_id | dim_procedimento | procedimento_id |
| fato_internacao | paciente_id | dim_paciente | paciente_id |
| fato_internacao | unidade_id | dim_unidade_saude | unidade_id |
| fato_internacao | leito_tipo_id | dim_leito_tipo | leito_tipo_id |
| fato_leito_dia | unidade_id | dim_unidade_saude | unidade_id |
| fato_leito_dia | leito_tipo_id | dim_leito_tipo | leito_tipo_id |
| fato_estoque_medicamento | unidade_id | dim_unidade_saude | unidade_id |
| fato_estoque_medicamento | medicamento_id | dim_medicamento | medicamento_id |
| fato_estoque_medicamento | fornecedor_id | dim_fornecedor | fornecedor_id |
| fato_vacinacao | paciente_id | dim_paciente | paciente_id |
| fato_vacinacao | unidade_id | dim_unidade_saude | unidade_id |
| fato_vacinacao | campanha_id | dim_campanha_vacinacao | campanha_id |
