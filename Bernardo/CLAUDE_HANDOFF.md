# Implementacao obrigatoria — Bernardo (continuacao no Claude)

## Objetivo do usuario
Integrar a preparacao do ambiente na interface principal de chat/HUD que ja existe. Nao criar outra janela, wizard, PowerShell WinForms, instalador separado ou tela paralela.

## Fluxo esperado
1. `Start Bernardo.cmd` abre diretamente a interface principal de chat/HUD.
2. Antes de habilitar o chat, a propria interface verifica se o Ollama portatil local existe e se e utilizavel. Nao considerar apenas a existencia do arquivo: validar `ollama.exe --version`, iniciar `ollama serve` em segundo plano com ambiente local e aguardar uma verificacao HTTP real em `/api/tags`.
3. Se estiver ausente/invalido, a propria interface mostra estado, progresso real do download, extracao e verificacao. O download deve ser feito em worker/thread para nao bloquear a interface. Em falha, manter a interface aberta, exibir diagnostico/log e oferecer tentar novamente.
4. Usar o ZIP oficial standalone do Ollama para Windows x64, sem instalar o aplicativo global. Validar o ZIP antes de extrair (integridade do arquivo/CRC), validar o executavel depois e validar o servidor HTTP depois de iniciar. Nao declarar sucesso apenas porque o download terminou.
5. Isolar tudo em `Bernardo/ollama/`: executavel e `ollama/models`. Configurar `OLLAMA_MODELS` e `OLLAMA_HOST=127.0.0.1:11435` antes de iniciar o processo. Nao depender de uma instalacao global nem conflitar com Ollama global na porta 11434.
6. Nao executar `ollama pull`, nao baixar modelo automaticamente e nao exigir modelo para abrir o app.
7. Dentro do chat, oferecer seletor de modelo que liste arquivos locais `models/**/*.gguf` (incluindo subpastas). Atualizar a lista ao iniciar e permitir atualizar manualmente. Selecionar um GGUF deve usar backend local compatível (llama.cpp/llama-server) e apresentar erro claro se o runtime necessário estiver ausente; não fingir que Ollama carrega GGUF diretamente por simples seleção. Não baixar modelos.
8. Corrigir a falha de `uv sync` com diagnóstico baseado na saída real. O projeto declara `requires-python >=3.11,<3.14`; testar Python 3.12/3.13 e extras um por vez para identificar a dependência que falha. Não mascarar código de saída nem assumir que instalar Node resolve erro Python.
9. Ao concluir verificações, abrir/continuar a interface principal e habilitar o chat. Não abrir terminal visível.

## Arquivos relevantes já encontrados
- `Start Bernardo.cmd`: atualmente inicia `scripts\\bernardo-setup.ps1 -Launch`.
- `scripts/bernardo-setup.ps1`: atualmente cria uma janela WinForms separada, baixa/extrai Ollama, executa `uv sync`, instala frontend e inicia Ollama; também executa `ollama pull qwen3.5:2b`. Essa arquitetura contraria o pedido.
- `src/ultron/ultron_desktop.py`: launcher desktop que inicia backend e HUD existentes.
- `frontend/src/components/Chat/InputArea.tsx`: entrada do chat.
- `frontend/src/components/CommandPalette.tsx`: seletor de modelos já existente.
- `frontend/src/components/SetupScreen.tsx` e `InferenceSourceSetup.tsx`: telas de configuração existentes; não criar uma nova interface de instalação.
- `pyproject.toml`: Python suportado `>=3.11,<3.14`; extras desktop/voice/ultron-desktop/browser.

## Restrições
- Não alterar o design principal do chat sem necessidade.
- Não remover funções atuais do Ultron.
- Não instalar/baixar modelo automaticamente.
- Não depender de Ollama instalado globalmente.
- Não apresentar como testado no Windows se não foi executado em Windows.

## Testes de aceitação obrigatórios
- Cenário A: Ollama local ausente → chat abre, mostra progresso na própria interface, baixa, valida ZIP/exe, inicia serviço, valida `/api/tags`, e libera chat.
- Cenário B: Ollama já instalado e servidor desligado → detecta, inicia e valida sem baixar novamente.
- Cenário C: servidor já ativo na porta 11435 → reutiliza sem iniciar duplicado.
- Cenário D: download interrompido/ZIP inválido → interface continua aberta, erro detalhado e retry.
- Cenário E: `models/` com zero, um e vários `.gguf` → seletor lista corretamente; zero modelos não impede abrir app.
- Cenário F: nenhum modelo local → chat continua aberto e informa para selecionar/adicionar GGUF; não faz pull.
- Cenário G: Python 3.13 e Python 3.12 → `uv sync` testado e erro real corrigido/documentado.
- Entregar ZIP íntegro e informar explicitamente quais testes foram realmente executados.
