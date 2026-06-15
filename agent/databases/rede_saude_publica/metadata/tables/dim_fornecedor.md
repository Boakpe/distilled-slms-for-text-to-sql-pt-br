# Tabela: saude_publica.dim_fornecedor

## Descrição
Tabela dimensão contendo os fornecedores responsáveis pelo abastecimento do estoque de medicamentos da rede.

## Colunas

| Coluna | Tipo | Descrição |
|--------|------|-------------|
| fornecedor_id | int4 | **PK**. Identificador único do fornecedor. |
| nome_fornecedor | text | Nome do fornecedor. |
| estado_sede | char(2) | UF de sede do fornecedor. |
| natureza_juridica | text | Natureza jurídica do fornecedor.<br>**Valores:** `Privada`, `Publica`. |

## Relacionamentos
- Referenciado por `fato_estoque_medicamento.fornecedor_id`
