# Tabela: saude_publica.fato_atendimento

## Descrição
Tabela fato registrando os atendimentos realizados na rede, incluindo consultas, urgências, retornos, atendimentos ambulatoriais e vacinação.

## Regras de Negócio
- `status_atendimento = 'realizado'` identifica atendimento concluído.
- A tabela mistura naturezas diferentes de atendimento; valide `tipo_atendimento` antes de agregar ou comparar produção.
- Nem todo atendimento gera procedimento em `fato_atendimento_procedimento`.

## Colunas

| Coluna | Tipo | Descrição |
|--------|------|-------------|
| atendimento_id | int4 | **PK**. Identificador único do atendimento. |
| paciente_id | int4 | FK para `dim_paciente.paciente_id`. Paciente atendido. |
| unidade_id | int4 | FK para `dim_unidade_saude.unidade_id`. Unidade onde o atendimento ocorreu. |
| profissional_id | int4 | FK para `dim_profissional.profissional_id`. Profissional responsável pelo atendimento. |
| data_atendimento | timestamp | Data e hora do atendimento. |
| tipo_atendimento | text | Tipo assistencial do atendimento.<br>**Valores:** `consulta`, `retorno`, `ambulatorial`, `urgencia`, `vacinacao`. |
| canal_entrada | text | Canal pelo qual o atendimento entrou na rede.<br>**Valores:** `espontaneo`, `regulacao`, `telefone`, `app_sus`, `encaminhamento`, `busca_ativa`. |
| status_atendimento | text | Situação do atendimento.<br>**Valores:** `realizado`, `cancelado`, `faltou`. |
| tempo_espera_min | int4 | Tempo de espera até o atendimento, em minutos. |
| custo_total | numeric(10, 2) | Custo total do atendimento em reais sintéticos. |
| retorno_agendado | bool | Indica se houve retorno agendado após o atendimento. |
| classificacao_risco | text | Classificação de risco do atendimento.<br>**Valores:** `vermelho`, `amarelo`, `verde`, `azul`. |

## Relacionamentos
- `paciente_id` → `dim_paciente.paciente_id`
- `unidade_id` → `dim_unidade_saude.unidade_id`
- `profissional_id` → `dim_profissional.profissional_id`
- Referenciado por `fato_atendimento_procedimento.atendimento_id`

## Notas
- Quando a pergunta pedir custo, confirme se o interesse é o custo do atendimento (`custo_total`) ou o valor detalhado dos procedimentos vinculados.
