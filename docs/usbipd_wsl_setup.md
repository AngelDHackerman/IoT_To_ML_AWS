# Por qué el ESP32 no aparece en WSL2 y cómo solucionarlo con usbipd-win

## El problema: WSL2 no ve dispositivos USB por defecto

WSL2 (Windows Subsystem for Linux versión 2) corre dentro de una **máquina virtual ligera** administrada por Hyper-V. Esto le da ventajas de rendimiento y compatibilidad con Linux, pero introduce una limitación importante:

> **WSL2 no tiene acceso directo al bus USB físico de Windows.**

Cuando conectas el ESP32 por USB, Windows lo registra como un puerto serie virtual (en este caso `COM7`, a través del chip Silicon Labs CP210x USB-to-UART Bridge). Sin el puente correcto, WSL2 simplemente no sabe que ese dispositivo existe, por lo que comandos como `ls /dev/ttyUSB*` no devuelven nada.

### ¿Por qué `/dev/ttyS7` tampoco funcionó?

`/dev/ttySN` en WSL mapea a `COMN` de Windows **solo para puertos serie físicos o virtuales de bajo nivel**. Los dispositivos USB-to-Serial como el CP210x del ESP32 **no se exponen por esa vía** en WSL2. Por eso `/dev/ttyS7` y `/dev/ttyS6` daban `Input/output error` — el archivo existía en el sistema pero no había hardware real detrás.

---

## La solución: usbipd-win

[usbipd-win](https://github.com/dorssel/usbipd-win) es una herramienta oficial de Microsoft que implementa el protocolo **USB/IP** en Windows. Este protocolo permite exportar dispositivos USB físicos a través de la red (o en este caso, a la VM interna de WSL2).

En términos simples: actúa como un puente que toma el dispositivo USB de Windows y lo "enchufa" virtualmente dentro de WSL2, donde aparece como `/dev/ttyUSB0` (o similar).

---

## Comandos ejecutados (una sola vez por sesión)

### 1. Instalación (solo la primera vez)

En PowerShell como Administrador:

```powershell
winget install --interactive --exact dorssel.usbipd-win
```

Esto instala el servicio `usbipd` en Windows que corre en background.

### 2. Ver los dispositivos USB disponibles

```powershell
usbipd list
```

Muestra todos los dispositivos USB conectados y su `BUSID` (identificador de bus). Ejemplo de output:

```
BUSID  VID:PID    DEVICE                                       STATE
2-3    10c4:ea60  Silicon Labs CP210x USB to UART Bridge (COM7) Not shared
```

### 3. Compartir el dispositivo (primera vez por dispositivo)

```powershell
usbipd bind --busid 2-3
```

Marca el dispositivo como "compartible" con WSL. Solo es necesario hacerlo **una vez por dispositivo**; sobrevive reinicios de Windows.

### 4. Conectar el dispositivo a WSL

```powershell
usbipd attach --wsl --busid 2-3
```

"Enchufa" el dispositivo dentro de WSL2. A partir de este momento, en WSL aparece como `/dev/ttyUSB0`.

> **Nota:** El comando `attach` hay que repetirlo **cada vez que reinicias Windows o reconectas el ESP32**. El `bind` solo se hace una vez.

---

## Resultado

Después de ejecutar `attach`, desde la terminal WSL:

```bash
ls /dev/ttyUSB*
# /dev/ttyUSB0
```

Y PlatformIO puede compilar y flashear normalmente:

```bash
cd ~/IoT_to_ML/esp32-firmware
pio run -t upload
pio device monitor
# → {"temperature_c":16,"humidity_pct":57.2,"timestamp_ms":59678}
```

---

## Diagrama de flujo

```
[ESP32] ──USB──► [Windows COM7]
                      │
                 usbipd-win (servicio en background)
                      │
                 usbipd attach --wsl
                      │
                      ▼
               [WSL2 /dev/ttyUSB0]
                      │
                 pio / python bridge
                      │
                      ▼
                  [S3 bronze]
```

---

## Referencia rápida (cheat sheet)

| Acción | Comando | Cuándo |
|---|---|---|
| Ver dispositivos | `usbipd list` (PowerShell admin) | Siempre que quieras verificar |
| Compartir dispositivo | `usbipd bind --busid <id>` (PowerShell admin) | Una vez por dispositivo |
| Conectar a WSL | `usbipd attach --wsl --busid <id>` (PowerShell admin) | Cada sesión / reconexión |
| Verificar en WSL | `ls /dev/ttyUSB*` | Tras hacer attach |
| Desconectar | `usbipd detach --busid <id>` (PowerShell admin) | Si necesitas el puerto en Windows |
