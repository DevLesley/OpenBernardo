import { useEffect, useRef, useState } from 'react';
import { Check, Mic, Square } from 'lucide-react';
import { authHeaders } from '../lib/api';

/** Tour inicial do Bernardo; o passo VOICE grava a impressão vocal do dono. */
export const VOICE = 4;
const MAX_MS = 10000;

type Clip = { blob: Blob; secs: number };
type Voice = { lines: string[]; enrolled: boolean } | null;

// O que o Bernardo sabe fazer, agrupado, com exemplos para falar.
const SKILLS: Array<[string, string, string]> = [
  ['Dia a dia', 'Clima, busca na web, notícias, lembretes, Google Agenda e resumo matinal', '“Bernardo, me lembra às 18h de ligar para a mãe”'],
  ['E-mail', 'Lê seus e-mails não lidos do Gmail e prepara rascunhos; nada é enviado sem você confirmar', '“Bernardo, tem algum e-mail novo?”'],
  ['Seu PC', 'Abre e fecha apps e sites, encontra e move arquivos, música e volume, brilho, bloqueio, suspensão e limpeza de temporários', '“Bernardo, abre o Spotify e aumenta o volume”'],
  ['Tela e navegador', 'Lê o que está na sua tela e controla o navegador (abrir, clicar, digitar e ler páginas)', '“Bernardo, o que tem na minha tela?”'],
  ['Sistema', 'CPU, memória, GPU e uso de apps ao vivo; verificação completa do sistema em porcentagem', '“Bernardo, faz uma verificação do sistema”'],
  ['Memória', 'Lembra fatos que você conta, recupera ou esquece quando pedir', '“Bernardo, lembra que eu moro em São Paulo”'],
  ['Autodiagnóstico', 'Executa seus próprios testes, verifica a saúde do PC e reinicia quando necessário', '“Bernardo, faz um autoteste”'],
  ['Segurança', 'Reconhecimento de bug bounty em programas autorizados, com achados e relatório', '“Bernardo, inicia um bug bounty em example.com”'],
  ['Sua voz', 'Responde apenas à sua voz depois de aprendê-la. Redefina quando quiser nas Configurações', '“Bernardo, aprende minha voz” · “esquece minha voz”'],
];

export function UltronTour({ start, onClose }: { start: number; onClose: () => void }) {
  const [step, setStep] = useState(start);
  const [voice, setVoice] = useState<Voice>(null);
  useEffect(() => {
    fetch('/v1/ultron/voice', { headers: authHeaders() })
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => d && setVoice(d))
      .catch(() => undefined);
  }, []);
  const steps = ['Boas-vindas', 'Conversando', 'O que posso fazer', 'Sua tela', 'Sua voz', 'Pronto'];
  const last = step === steps.length - 1;
  const close = () => (voice && !voice.enrolled && step !== VOICE ? setStep(VOICE) : onClose());
  return (
    <div className="jv-scrim jv-tour-scrim">
      <section className="jv-panel jv-tour" role="dialog" aria-modal="true" aria-label={`Configuração: ${steps[step]}`}>
        <div className="jv-tour-dots" aria-hidden>
          {steps.map((s, i) => <span key={s} className={i === step ? 'on' : i < step ? 'done' : ''} />)}
        </div>
        <small className="jv-tour-count">Passo {step + 1} de {steps.length} · {steps[step]}</small>
        {step === 0 && (
          <>
            <h2>Eu sou o Bernardo</h2>
            <p>Seu assistente neste PC. Respondo perguntas, controlo seu computador, leio seus e-mails, crio lembretes e acompanho o sistema, tudo por voz.</p>
            <p>Este guia rápido mostra como funciona e aprende sua voz para que eu obedeça apenas a você. Leva cerca de um minuto.</p>
          </>
        )}
        {step === 1 && (
          <>
            <h2>Conversando comigo</h2>
            <ul>
              <li>Comece com <b>“Bernardo”</b> e faça seu pedido. Por um minuto depois de responder, basta continuar falando.</li>
              <li>Pressione <kbd>Espaço</kbd> ou clique na esfera para ligar/desligar a escuta.</li>
              <li>Fale por cima de mim ou diga <b>“parar”</b> para me interromper.</li>
              <li>Prefere digitar? Use a caixa na parte inferior.</li>
              <li>Tudo que envia, apaga, paga ou publica espera o seu <b>“sim”</b>.</li>
            </ul>
          </>
        )}
        {step === 2 && (
          <>
            <h2>O que posso fazer</h2>
            <dl className="jv-skills">
              {SKILLS.map(([name, what, ex]) => (
                <div key={name}>
                  <dt>{name}</dt>
                  <dd>{what}<small>{ex}</small></dd>
                </div>
              ))}
            </dl>
          </>
        )}
        {step === 3 && (
          <>
            <h2>Sua tela</h2>
            <ul>
              <li><b>Esquerda:</b> transcrição do que conversamos.</li>
              <li><b>Direita:</b> Sistema (CPU, memória, GPU, velocidade), Agora (o que estou fazendo) e Autoteste.</li>
              <li>Clique no título de um cartão para recolhê-lo.</li>
              <li><b>Canto superior direito:</b> tudo que eu fiz e Configurações (onde você pode redefinir sua voz e rever este guia).</li>
            </ul>
          </>
        )}
        {step === VOICE && <VoiceSetup voice={voice} setVoice={setVoice} />}
        {last && (
          <>
            <h2>Tudo pronto</h2>
            <p>Experimente dizer:</p>
            <ul>
              <li>“Bernardo, como está o clima?”</li>
              <li>“Bernardo, faz uma verificação do sistema.”</li>
              <li>“Bernardo, me lembra em dez minutos de alongar.”</li>
            </ul>
            <p>Pressione <kbd>Espaço</kbd> para começar a ouvir.</p>
          </>
        )}
        <footer className="jv-tour-foot">
          {!last && <button className="jv-reset" onClick={step === VOICE ? onClose : close}>{step === VOICE ? 'Depois' : 'Pular guia'}</button>}
          <span />
          {step > 0 && <button className="jv-reset" onClick={() => setStep(step - 1)}>Voltar</button>}
          <button className="jv-reset jv-go" onClick={() => (last ? close() : setStep(step + 1))} autoFocus>
            {last ? 'Concluir' : 'Próximo'}
          </button>
        </footer>
      </section>
    </div>
  );
}

function VoiceSetup({ voice, setVoice }: { voice: Voice; setVoice: (v: Voice) => void }) {
  const lines = voice?.lines ?? [];
  const enrolled = !!voice?.enrolled;
  const setEnrolled = (e: boolean) => setVoice({ lines, enrolled: e });
  const [clips, setClips] = useState<(Clip | null)[]>([null, null, null]);
  const [rec, setRec] = useState<number | null>(null);
  const [secs, setSecs] = useState(0);
  const [status, setStatus] = useState('');
  const recRef = useRef<{ r: MediaRecorder; stream: MediaStream; t0: number; timer: number } | null>(null);

  useEffect(() => () => recRef.current?.stream.getTracks().forEach((t) => t.stop()), []);

  const stop = () => recRef.current?.r.state === 'recording' && recRef.current.r.stop();

  const record = async (i: number) => {
    if (rec !== null) return stop();
    setStatus('');
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
      const r = new MediaRecorder(stream);
      const parts: Blob[] = [];
      r.ondataavailable = (e) => e.data.size && parts.push(e.data);
      const t0 = performance.now();
      r.onstop = () => {
        clearInterval(recRef.current?.timer);
        stream.getTracks().forEach((t) => t.stop());
        const s = (performance.now() - t0) / 1000;
        recRef.current = null;
        setRec(null);
        if (s < 1.5) return setStatus('Ficou curto demais. Clique em gravar, leia a frase inteira e depois pare.');
        setClips((c) => c.map((x, j) => (j === i ? { blob: new Blob(parts, { type: r.mimeType }), secs: s } : x)));
      };
      r.start();
      const timer = window.setInterval(() => {
        const ms = performance.now() - t0;
        setSecs(ms / 1000);
        if (ms > MAX_MS) r.stop();
      }, 100);
      recRef.current = { r, stream, t0, timer };
      setSecs(0);
      setRec(i);
    } catch (e) {
      setStatus(`Microfone indisponível: ${(e as Error).message}`);
    }
  };

  const save = async () => {
    const form = new FormData();
    clips.forEach((c, i) => c && form.append(`clip${i}`, c.blob, `clip${i}.webm`));
    setStatus('Aprendendo sua voz…');
    try {
      const r = await fetch('/v1/ultron/voice', { method: 'POST', headers: authHeaders(), body: form });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || `erro ${r.status}`);
      setEnrolled(true);
      setClips([null, null, null]);
      setStatus('Pronto. A partir de agora obedeço apenas à sua voz.');
    } catch (e) {
      setStatus(`Não foi possível salvar: ${(e as Error).message}`);
    }
  };

  const forget = async () => {
    await fetch('/v1/ultron/voice', { method: 'DELETE', headers: authHeaders() }).catch(() => undefined);
    setEnrolled(false);
    setStatus('Esquecida. Volto a responder a qualquer voz até você gravar novamente.');
  };

  const next = clips.findIndex((c) => !c);
  return (
    <>
      <h2>Sua voz</h2>
      <p>
        {enrolled
          ? 'Eu já conheço sua voz. Grave novamente para substituí-la.'
          : 'Leia cada frase em voz alta com sua voz normal. Uso isso para diferenciar você da minha própria voz, de vídeos e de outras pessoas.'}
      </p>
      <ol className="jv-voice">
        {(lines.length ? lines : ['…', '…', '…']).map((line, i) => (
          <li key={i} className={rec === i ? 'rec' : clips[i] ? 'ok' : i === next ? 'next' : ''}>
            <span className="jv-voice-line">“{line}”</span>
            <button
              className="jv-icon"
              onClick={() => void record(i)}
              disabled={!lines.length || (rec !== null && rec !== i)}
              aria-label={rec === i ? 'Parar gravação' : clips[i] ? 'Gravar novamente' : 'Gravar'}
            >
              {rec === i ? <Square size={16} /> : clips[i] ? <Check size={16} /> : <Mic size={16} />}
            </button>
            {rec === i && <small className="jv-voice-rec">● Gravando {secs.toFixed(1)} s · clique para parar</small>}
          </li>
        ))}
      </ol>
      <div className="jv-voice-actions">
        <button className="jv-reset jv-go" onClick={() => void save()} disabled={next !== -1 || rec !== null}>
          Salvar como minha voz
        </button>
        {enrolled && <button className="jv-reset" onClick={() => void forget()}>Redefinir minha voz</button>}
      </div>
      <p className="jv-voice-status" role="status">{status}</p>
    </>
  );
}
