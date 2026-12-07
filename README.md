# PadMIDI

Convierte un mando de Xbox (USB, XInput) en un controlador MIDI para mapear macros o cualquier parámetro de Ableton (u otro DAW).
Solo necesita Python 3.11+ y no tiene dependencias externas.

## Puesta en marcha (una sola vez)

1. Instala **loopMIDI** (gratis, de Tobias Erichsen) y crea un puerto con el botón `+`. Por defecto se llama `loopMIDI Port`.
2. Conecta el mando por USB.
3. Ejecuta `run.bat --list` y comprueba que aparece el puerto de loopMIDI.

`run.bat` abre la ventana de PadMIDI. Con `run.bat --consola` funciona sin ventana.

## Mitades y bancos

El mando se divide en dos **mitades** que cambian de banco por separado:

| | Mitad izquierda | Mitad derecha |
|---|---|---|
| Stick | stick izquierdo | stick derecho |
| 4 botones | cruceta ↑ → ↓ ← | Y B A X |
| Banco siguiente | **LB** | **RB** |
| Banco anterior | **LT** (gatillo) | **RT** (gatillo) |
| Clic del stick | **LS**: enlace igual | **RS**: enlace inverso |

- Al arrancar hay **2 bancos**, uno en cada mitad. Con **+ Añadir banco** se crean más, hasta 8. Con solo 2 bancos, LB/LT/RB/RT no hacen nada.
- Un banco no puede estar en las dos mitades a la vez: al cambiar, se salta el que tiene la otra mitad.
- **Cada banco envía por su canal MIDI** (banco N = canal N) y con los mismos CC, esté en la mitad que esté. Lo mapeas una vez y funciona en los dos lados: en la izquierda los botones son la cruceta y en la derecha Y B A X (Y = ↑, B = →, A = ↓, X = ←).
- Al cambiar de banco, el mando vibra en el lado que ha cambiado (N pulsos = banco N), y los controles que dejas "vuelven a reposo" como si soltaras el mando. Los knobs y toggles se quedan como estaban.

| Hueco del banco | CC |
|---|---|
| Stick ← → | 20 (o → en throws), 21 (← en throws) |
| Stick ↑ ↓ | 22 (o ↑ en throws), 23 (↓ en throws) |
| Botón ↑ / → / ↓ / ← | 102 / 103 / 104 / 105 |

## Enlace de sticks

Para mover los efectos de los dos sticks a la vez con un solo pulgar:

- **Clic LS**: el stick izquierdo mueve los dos sticks exactamente igual. El stick derecho no hace nada.
- **Clic RS**: el stick derecho mueve los dos, y el izquierdo hace lo inverso (derecho abajo-derecha = izquierdo arriba-izquierda). El stick izquierdo no hace nada.
- Pulsar el mismo clic otra vez vuelve a la normalidad. Pulsar el otro clic cambia directamente de modo.
- Al activarlo, vibra una vez el lado que manda; al quitarlo, vibran los dos. La ventana lo indica en azul.

Cada banco aplica sus propios ajustes (modo, curva, rango…) al movimiento que recibe.

## La ventana

Muestra cada mitad en vivo y permite configurar el banco que tiene cada una. Los cambios se aplican al momento y se guardan solos en `config.toml`.

- **Ejes**: modo **Centro 64** (pan), **Throws** (0 en reposo, un CC por dirección) o **Knob** (se queda donde lo dejas). También zona muerta, curva, mínimo, máximo, suavizado, velocidad (knob) e invertir.
- **Botones**: **Hold** (on mientras pulsas) o **Toggle**.
- **Nombres** para el banco y para cada control.
- **Modo aprender** y **Siempre encima**.

## En Ableton

1. Ve a *Preferences → Link, Tempo & MIDI*. En la fila **Input** de `loopMIDI Port`, activa **Remote**.
2. En la ventana, marca **Modo aprender**: solo se envía el control que más se mueve, para que no se mapee el eje equivocado.
3. En Ableton pulsa **Ctrl+M**, haz clic en un macro o parámetro y mueve el control del mando. Repite con el resto y pulsa Ctrl+M para salir.
4. Desmarca **Modo aprender**.

## Consejos

- **Knobs y el ratón**: si mueves con el ratón un parámetro mapeado a un knob, el mando y Ableton se desincronizan. Pon *Takeover Mode = Value Scaling* en las preferencias MIDI de Ableton.
- **Throws**: mapéalos a envíos de reverb o delay, a un filtro o a un "dry/wet". Al soltar el stick vuelven solos.
- Si cambias el modo de un eje, el mapeo sigue: centro 64 y knob usan el primer CC del eje, igual que la dirección →/↑ de los throws.

## Opciones

```
run.bat [--consola] [--list] [-m/--monitor] [-l/--learn] [--dry-run] [-p PUERTO] [-c CONFIG]
```

Tests: `py -m unittest discover -s tests`
