# Vozes Offline Gratuitas e Redistribuíveis (pt-BR)

O Bernardo suporta automaticamente qualquer voz neural **Piper (`.onnx` + `.onnx.json`)** colocada nesta pasta `voices/`, 100% offline, e aplica o efeito **J.A.R.V.I.S. / Ultron** (grave profundo + ressonância metálica com micro-flanger).

## Voz padrão recomendada: `pt_BR-faber-medium` (CC0)
- **Licença:** **CC0 1.0 Universal** (domínio público — gratuita para uso pessoal, comercial e redistribuição).
- **Gênero / Idioma:** Masculina, Português (Brasil).
- **Arquivos oficiais (`rhasspy/piper-voices`):**
  - Modelo: https://huggingface.co/rhasspy/piper-voices/resolve/main/pt/pt_BR/faber/medium/pt_BR-faber-medium.onnx
  - Config: https://huggingface.co/rhasspy/piper-voices/resolve/main/pt/pt_BR/faber/medium/pt_BR-faber-medium.onnx.json
  - Model Card: https://huggingface.co/rhasspy/piper-voices/raw/main/pt/pt_BR/faber/medium/MODEL_CARD

## Outras opções masculinas pt-BR (CC0, Piper)
Basta baixar os arquivos `.onnx` e `.onnx.json` e colocar aqui em `voices/`:
- `pt_BR-cadu-medium` — https://huggingface.co/rhasspy/piper-voices/tree/main/pt/pt_BR/cadu/medium
- `pt_BR-jeff-medium` — https://huggingface.co/rhasspy/piper-voices/tree/main/pt/pt_BR/jeff/medium

## Alternativa opcional: Kokoro-82M (Apache 2.0)
Se você instalar o extra `voice` (`kokoro`), também pode usar as vozes masculinas brasileiras `pm_alex` e `pm_santa`, licenciadas sob **Apache 2.0** (uso livre e redistribuível com aviso de licença).

O `Start Bernardo.cmd` tenta baixar automaticamente a voz `pt_BR-faber-medium` e o pacote `piper-tts` na primeira execução com internet. Se estiver offline, o Bernardo continua funcionando normalmente usando a voz local do Windows com o mesmo efeito metálico.
