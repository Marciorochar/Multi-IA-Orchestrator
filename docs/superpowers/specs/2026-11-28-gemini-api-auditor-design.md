# Auditoria automática pela API do Gemini

**Status:** aprovado em 2026-11-28. Implementado sem rede e **desativado**: o teste real aguarda a chave do usuário. Substitui a abordagem via `agy` de [2026-11-28-gemini-auditor-design.md](2026-11-28-gemini-auditor-design.md), cujo gate não passou.

## Intenção
O **Gemini 4 Neon** decide sozinho a auditoria do modo experimental, pela API paga, recebendo o relatório e os arquivos de texto do commit, com limite de tamanho.

## Abordagens
| Abordagem | Contrapartida |
|---|---|
| `agy` no computador | Descartada: leu fora da cópia e rodou ferramentas externas. |
| **API, todos os textos do commit com limite (escolhida pelo usuário)** | Confere o que o Claude pode ter omitido; mais dados e custo. |
| API, só os arquivos citados | O Claude escolheria o que o auditor vê. |
| API, escolha manual | Trabalho em cada execução. |

## O que é enviado
- Objetivo, instruções do planejador, relatório do Claude e os arquivos do **mesmo commit fixado** usado pelo Claude. Nada da pasta original.
- Ficam de fora: binários e textos que não são UTF-8, links, e nomes sensíveis (`.env`, `.env.*` exceto `.env.example`, `*.pem`, `*.key`, `*.pfx`, `*.p12`, `id_rsa*`, `id_ed25519*`, `credentials*.json`). **Isso não detecta segredos dentro de outros arquivos.** O auditor é informado dos nomes excluídos.
- **Antes do `sim`**, o programa mostra quantos arquivos vão, quais ficaram de fora, o tamanho estimado e o custo estimado, e informa o envio ao Google e a aprovação automática.
- **Limite: 200.000 tokens de entrada**, estimados localmente (bytes UTF-8 / 3, arredondado para cima; é estimativa, não garantia). Se os arquivos já passarem, a execução termina antes de chamar o Claude. Se com o relatório passar, termina sem aprovar. Nunca há corte de conteúdo.

## Requisição
`POST https://generativelanguage.googleapis.com/v1beta/interactions`, com a biblioteca padrão do Python (sem nova dependência).
- Cabeçalhos: `x-goog-api-key`, `Content-Type: application/json`, `Api-Revision: 2026-05-20`.
- `model: "gemini-4-neon"`; `store: false`; `generation_config`: `thinking_level: "medium"`, `max_output_tokens: 16000` (inclui raciocínio), `tool_choice: "none"`.
- **Sem o campo `tools`.**
- `response_format`: JSON com `approved` (booleano) e `feedback` (texto). Validado também pelo programa.
- Redirecionamentos são recusados, para a chave não seguir para outro endereço. Certificados verificados normalmente.

## Chave
- Lida somente de `GEMINI_API_KEY`, configurada pelo próprio usuário. Nunca em argumento, URL, arquivo, log ou mensagem de erro.
- **Removida do ambiente do Claude Code**, junto com `GOOGLE_API_KEY` (hoje seriam herdadas).

## Falha fecha
Encerram **sem aprovar**: chave ausente; erro HTTP (inclusive bloqueio de segurança, `400`); tempo esgotado; status diferente de `completed` (inclusive `incomplete`); passo diferente de `user_input`, `thought` ou `model_output`; `total_tool_use_tokens` maior que zero; JSON inválido, campo ausente, extra ou de tipo errado; reprovação sem comentário. Sem repetição automática e sem troca de auditor. Mensagens usam códigos fixos, sem o corpo da resposta.

## Tempo, cancelamento e custo
- A espera conta no limite dos agentes (900 s). `Ctrl+C` abandona a espera na hora; **não garante** que o Google pare o processamento ou deixe de cobrar.
- No máximo uma chamada por ciclo, até 3 ciclos.
- Após cada auditoria, mostra os tokens informados pela API e o custo **estimado** (US$ 3 por milhão de entrada e US$ 15 de saída, consultados em 2026-11-28; preços podem mudar).
- Isso não é teto de cobrança. Alertas de faturamento ficam a cargo do usuário.

## Uso
- Linha de comando: `--auditor gemini` (padrão, como já aprovado) ou `--auditor humano`.
- Decisão minha: no `.exe`, que não recebe argumentos, uma pergunta escolhe entre "Gemini (pago)" e "eu mesmo".
- A conclusão informa `approved_by: "gemini-4-neon"`. Relatório, decisão e motivo aparecem na tela. Reprovação volta ao ChatGPT.

## Verificação antes de ativar
1. **Sem rede:** testes automáticos contra um servidor local falso: corpo e cabeçalhos exatos, chave nunca exposta, redirecionamento recusado, cada falha, seleção de arquivos, limite e cancelamento.
2. **Teste real**, com a chave do usuário e conteúdo descartável (custo estimado de centavos):
   - a API aceita os campos acima;
   - com `store: false`, a interação não pode ser recuperada depois (se houver identificador);
   - um pedido para pesquisar na web e abrir um endereço não gera passos nem tokens de ferramenta;
   - uso e status vêm no formato esperado.

Se algum item falhar, o Gemini não é ativado. Após a revisão: o armazenamento usa um controle com `store: true` (recuperado e depois apagado), os contadores de uso precisam vir explícitos e a resposta ao pedido de ferramentas é exibida para leitura antes da ativação. O teste mostra o comportamento observado; **a documentação lida não garante** que a falta de `tools` desliga todas as ferramentas.

## Pré-requisitos do usuário
Projeto com faturamento ativo; chave restrita à API do Gemini em `GEMINI_API_KEY` (variável de usuário, para o `.exe` por duplo clique enxergar); conferir os termos, que exigem 18 anos ou mais e falam em uso profissional ou comercial.

## Riscos que permanecem
- Todo o texto enviado vai ao Google. `store: false` não elimina os registros de segurança previstos nos termos.
- Arquivos e relatório são conteúdo não confiável e podem tentar induzir a aprovação.
- A aprovação é opinião de um modelo, sem executar testes.

## Fora do escopo
Escrita de arquivos, interface gráfica, protótipo HTML, Codex e controle de gasto.

## Dependência
Usa a correção de programas externos e a cópia temporária, ainda com mudanças sem commit.
