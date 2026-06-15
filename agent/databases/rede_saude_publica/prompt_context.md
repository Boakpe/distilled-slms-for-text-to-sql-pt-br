<domain_glossary>
Este banco representa uma rede sintética de saúde pública brasileira. Conceitos importantes:

- **Atendimento realizado**: registro em `fato_atendimento` com `status_atendimento = 'realizado'`
- **Tempo de espera**: coluna `tempo_espera_min`, em minutos
- **Internação encerrada**: internação com `data_alta IS NOT NULL`
- **Tempo de permanência**: `data_alta - data_admissao`; ignore internações ainda em andamento quando a pergunta pedir média, mediana ou duração
- **Taxa de ocupação de leito**: `leitos_ocupados / NULLIF(leitos_operacionais - leitos_bloqueados, 0)`
- **Estoque crítico**: quando `quantidade_disponivel < estoque_minimo`
- **Posição mais recente de estoque**: use a maior `data_posicao` disponível em `fato_estoque_medicamento`
- **Profissional ativo**: `dim_profissional.ativo = true`
- **Unidade ativa**: `dim_unidade_saude.ativa = true`
- **Campanhas de influenza**: estão em `dim_campanha_vacinacao` e não equivalem a toda vacinação do banco; filtre pela campanha correta quando a pergunta pedir influenza

Quando a pergunta mencionar custo, confirme se ela quer custo de atendimento (`fato_atendimento.custo_total`), custo de internação (`fato_internacao.custo_total`) ou valor de procedimento (`fato_atendimento_procedimento.valor_unitario * quantidade`).
</domain_glossary>

<business_rules>
## Regras de Negócio Relevantes

- `fato_atendimento` mistura consultas, urgência, retornos e vacinação; valide o `tipo_atendimento`
- Nem todo atendimento realizado gera procedimento; `fato_atendimento_procedimento` deve ser usado apenas quando a pergunta exigir procedimentos
- `fato_leito_dia` é uma fotografia diária por hospital e tipo de leito
- `fato_estoque_medicamento` é temporal e representa uma posição por unidade, medicamento e data
- `fato_vacinacao` registra a aplicação da dose; cobertura populacional depende de regra explícita na pergunta
- `dim_municipio.populacao_estimada` já está no banco e pode ser usada para taxas por 10 mil habitantes
</business_rules>
