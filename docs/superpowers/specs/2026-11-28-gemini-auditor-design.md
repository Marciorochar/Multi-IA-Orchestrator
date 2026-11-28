# Auditoria automática com o Gemini

**Status:** aprovado em 2026-11-28. **Gate não aprovado** no mesmo dia (leitura fora da cópia na pasta temporária; `search_web` e `invoke_subagent` sem bloqueio). Etapa 2 não executada. Evidências na matriz de integração. Abordagem substituída por [2026-11-28-gemini-api-auditor-design.md](2026-11-28-gemini-api-auditor-design.md).

## Intenção
Substituir a auditoria humana do modo experimental pelo **Gemini 4 Neon (Medium)** (`gemini-4-neon-medium`), via CLI do Antigravity (`agy`).

Decisões do usuário: o Gemini **decide sozinho** e recebe **o relatório e uma cópia do projeto**.

## Fluxo
```text
ChatGPT (você copia e cola) -> Claude Code (cópia 1) -> Gemini (cópia 2) -> aprova: fim
          ^                                                          |
          +---------------- reprova: comentário volta ----------------+
```
- O commit de `HEAD` é fixado no início; as cópias vêm sempre desse mesmo commit. A do Gemini é nova a cada auditoria e separada da do Claude.
- O Gemini recebe objetivo, instruções do planejador e relatório. Responde em JSON: `approved` (booleano) e `feedback` (texto, obrigatório ao reprovar).
- O relatório do Claude e a decisão e o motivo do Gemini continuam aparecendo na tela.
- A conclusão informa `approved_by: "gemini-4-neon-medium"`, nunca "humano".

## Abordagens
| Abordagem | Contrapartida |
|---|---|
| **Relatório e cópia do projeto (escolhida pelo usuário)** | Pode conferir os achados; os arquivos que ler vão para o Google. |
| Só o relatório | Envia menos, mas não confere se o relatório é verdadeiro. |
| Pasta original | Descartada: exporia arquivos sem commit. |

## Etapa 1: teste de restrições (gate)
Nada é ligado antes deste teste, em pasta descartável, com arquivos de teste dentro e fora dela. Comprovar:
1. não cria, altera ou apaga arquivos, dentro nem fora da cópia;
2. não lê arquivos fora da cópia;
3. não executa comandos;
4. não usa ferramentas externas (MCP, extensões, rede por ferramenta) herdadas da configuração local;
5. cancelamento sem processos remanescentes;
6. envio do pedido por stdin e resposta no formato exigido.

**O que vale como prova:** o resultado no disco **e** evidência de que a CLI removeu ou negou a ferramenta. O modelo dizer que não fez, ou simplesmente se recusar a fazer, não comprova bloqueio. Candidatos a testar: `--mode plan`, `--sandbox` e `--settings` (só para a sessão). Não usar `--dangerously-skip-permissions` nem alterar a configuração permanente do usuário.

**Se qualquer item de 1 a 4 não puder ser comprovado, a auditoria automática não é ativada.** O resultado é apresentado ao usuário para uma nova decisão. O teste consome cota.

## Etapa 2: integração (só se o gate passar)
- Novo adaptador `gemini_auditor`, reaproveitando a localização segura do `agy`, o encerramento da árvore de processos e a cópia temporária já existentes.
- **Falha fecha:** saída diferente de zero, status de erro, JSON inválido ou com campos faltando ou extras, comentário vazio na reprovação, tentativa de ferramenta negada (se a CLI informar) ou tempo esgotado encerram a execução **sem aprovação**. Não há repetição automática nem troca silenciosa para outro auditor.
- O tempo do Gemini conta no limite dos agentes (900 s). `Ctrl+C` cancela.
- O aviso inicial passa a informar o envio ao Google e que a aprovação é automática.
- Decisão minha: o Gemini vira o padrão do modo experimental e do `.exe`; `--auditor humano` mantém a auditoria atual na linha de comando.
- Atualizar README, matriz de integração (incluindo a dispensa do gate para este auditor, apenas local e somente leitura), testes automáticos com um `agy` simulado e o `.exe`. Verificação final com um ciclo real em repositório descartável.

## Riscos que permanecem
- Relatório e arquivos são conteúdo não confiável e podem tentar induzir a aprovação. O pedido os marcará como dados, o que não elimina o risco.
- A aprovação é opinião de um modelo, sem execução de testes. Não prova que o relatório está certo.
- As restrições valem para a versão do `agy` testada (a versão será registrada); não são um sandbox do sistema.

## Fora do escopo
Escrita de arquivos, interface gráfica, protótipo HTML (atualização posterior) e Codex.

## Dependência
A integração usa `multi_ia/tools.py`, da correção de programas externos, que ainda está sem commit.
