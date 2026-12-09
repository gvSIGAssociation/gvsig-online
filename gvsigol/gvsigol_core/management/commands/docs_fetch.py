"""
Instala o actualiza la documentación central (los manuales de gvsig_doc) en un despliegue.

Descarga el paquete que publica el sitio de documentación (o usa un fichero ya descargado, para
instalaciones sin salida a Internet) y lo deja en la carpeta que lee el centro de documentación:
DOCS_ROOT o, si no está configurado, <carpeta de gvsigol>/../gvsig_doc/gvSIG. La sustitución es
atómica: si algo falla, se conserva la documentación que hubiera.

Cada release de gvSIG Online tiene su paquete, generado desde su rama de gvsig_doc. DOCS_BUNDLE_URL
puede llevar «{release}», que se sustituye por la release del despliegue (GVSIGOL_VERSION: 4.4.2 →
4.4; 4.5.0-dev → dev, la rama principal). Si el paquete de la release no está publicado (404), se
instala el general (la misma URL sin «{release}/», el que muestra la raíz del sitio) con un aviso:
así una release nueva no deja sin manuales mientras no se publica su rama. El paquete trae todos los idiomas; solo se instalan los
de LANGUAGES (o los de --langs) y, siempre, es, el idioma de origen y el único completo.

Uso:
    python manage.py docs_fetch                       # descarga DOCS_BUNDLE_URL de esta release
    python manage.py docs_fetch --release 4.4         # el paquete de otra release
    python manage.py docs_fetch --langs pt-br,en      # otros idiomas que los de LANGUAGES
    python manage.py docs_fetch --file manuales.tar.gz
    python manage.py docs_fetch --url https://.../paquete/4.5/manuales.tar.gz

Las imágenes Docker ya llevan el paquete (docker/gvsigol-back/build.sh): este comando es para
las instalaciones sin Docker o para actualizar la documentación sin reconstruir la imagen.
"""
import os
import re
import shutil
import tarfile
import tempfile
import urllib.error
import urllib.request

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from gvsigol_core import docs_center as dc

DEFAULT_URL = 'https://docs.gvsig-services.com/paquete/{release}/manuales.tar.gz'
MAX_BYTES = 1024 ** 3          # 1 GB: el paquete pesa unos pocos MB
TOP = 'gvSIG'


def default_destination():
    configured = str(getattr(settings, 'DOCS_ROOT', '') or '').strip()
    if configured.lower() in ('off', 'none', 'false', '0'):
        raise CommandError('DOCS_ROOT=%s: la documentación central está desactivada en esta instalación.' % configured)
    if configured:
        return configured
    base = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(dc.__file__))))
    return os.path.join(base, 'gvsig_doc', TOP)


class PackageNotFound(CommandError):
    """La dirección del paquete no existe (404): p. ej. una release aún sin publicar."""


class Command(BaseCommand):
    help = 'Instala o actualiza la documentación central (paquete de manuales de gvsig_doc)'

    def add_arguments(self, parser):
        source = parser.add_mutually_exclusive_group()
        source.add_argument('--url', help='URL del paquete (por defecto DOCS_BUNDLE_URL o %s)' % DEFAULT_URL)
        source.add_argument('--file', help='Paquete .tar.gz ya descargado')
        parser.add_argument('--dest', help='Carpeta de destino (por defecto DOCS_ROOT o ../gvsig_doc/gvSIG)')
        parser.add_argument('--release', help='Release del paquete (por defecto la de GVSIGOL_VERSION: %s)'
                                              % dc.docs_release())
        parser.add_argument('--langs', help='Idiomas que se instalan, separados por comas (por defecto los de '
                                            'LANGUAGES: %s). es se instala siempre.' % ','.join(dc.env_lang_codes()))

    def handle(self, *args, **options):
        dest = os.path.abspath(options['dest'] or default_destination())
        release = options['release'] or dc.docs_release()
        langs = [c for c in (dc._normalize_lang(x) for x in (options['langs'] or '').split(',')) if c] \
            or dc.env_lang_codes()
        self.keep_langs = set(langs) | {dc.SOURCE_LANG}
        if os.path.basename(dest) != TOP:
            raise CommandError('El destino debe ser una carpeta llamada %s (es la que contiene manuales.yml): %s'
                               % (TOP, dest))
        if os.path.exists(os.path.join(os.path.dirname(dest), '.git')):
            raise CommandError('%s es un checkout de gvsig_doc: actualícelo con git, no con este comando.' % dest)

        parent = os.path.dirname(dest)
        os.makedirs(parent, exist_ok=True)
        work = tempfile.mkdtemp(prefix='.docs_fetch-', dir=parent)
        try:
            template = options['url'] or getattr(settings, 'DOCS_BUNDLE_URL', '') or DEFAULT_URL
            archive = options['file'] or self._download_release(template, release, work)
            staged = self._extract(archive, work)
            self._swap(staged, dest)
        finally:
            shutil.rmtree(work, ignore_errors=True)

        version = os.path.join(dest, 'VERSION')
        text = open(version, encoding='utf-8').read().strip() if os.path.isfile(version) else ''
        detail = text.replace('\n', ', ')
        bundle_release = next((line.split(':', 1)[1].strip() for line in text.splitlines()
                               if line.startswith('release:')), None)
        if bundle_release and bundle_release != release:
            self.stdout.write(self.style.WARNING('El paquete es de la release %s y este despliegue es de la %s.'
                                                 % (bundle_release, release)))
        installed = sorted(d for d in os.listdir(os.path.join(dest, dc.DOCS_DIRNAME))
                           if d != 'assets' and os.path.isdir(os.path.join(dest, dc.DOCS_DIRNAME, d)))
        missing = [c for c in langs if c not in installed]
        if missing:
            self.stdout.write(self.style.WARNING('Idiomas sin traducción en el paquete (se mostrará el principal '
                                                 'del entorno o es): %s' % ', '.join(missing)))
        manuals = [m for m in dc.all_manuals() if m.is_central]
        self.stdout.write(self.style.SUCCESS('Documentación instalada en %s (%s). Idiomas: %s. Manuales centrales '
                                             'visibles: %s'
                                             % (dest, detail, ', '.join(installed),
                                                ', '.join('%s/%s' % (m.app, m.slug) for m in manuals)
                                                or 'ninguno (¿DOCS_ROOT apunta a otra carpeta?)')))

    def _download_release(self, template, release, work):
        """Descarga el paquete de la release. Si esa dirección no existe (la release aún no se ha
        publicado en el sitio), descarga el paquete general (la release que muestra la raíz del sitio)
        y lo avisa: mejor unos manuales de otra release que ninguno."""
        url = template.replace('{release}', release)
        try:
            return self._download(url, work)
        except PackageNotFound as e:
            general = template.replace('{release}/', '') if '{release}/' in template else None
            if not general or general == url:
                raise CommandError('No se ha podido descargar el paquete: %s' % e)
            self.stdout.write(self.style.WARNING(
                'No hay paquete publicado para la release %s (%s). Se instala el general: %s'
                % (release, e, general)))
            return self._download(general, work)

    def _download(self, url, work):
        if not url.startswith(('https://', 'http://')):
            raise CommandError('URL no válida: %s' % url)
        target = os.path.join(work, 'manuales.tar.gz')
        self.stdout.write('Descargando %s …' % url)
        try:
            with urllib.request.urlopen(url, timeout=60) as response, open(target, 'wb') as out:
                total = 0
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_BYTES:
                        raise CommandError('El paquete supera %d MB' % (MAX_BYTES // 1024 ** 2))
                    out.write(chunk)
        except CommandError:
            raise
        except urllib.error.HTTPError as e:
            if e.code in (403, 404, 410):
                raise PackageNotFound('HTTP %s en %s' % (e.code, url))
            raise CommandError('No se ha podido descargar el paquete: %s' % e)
        except Exception as e:
            raise CommandError('No se ha podido descargar el paquete: %s' % e)
        return target

    def _extract(self, archive, work):
        """Descomprime en una carpeta temporal admitiendo solo ficheros y carpetas bajo gvSIG/."""
        staged = os.path.join(work, 'nuevo')
        os.makedirs(staged)
        try:
            with tarfile.open(archive, 'r:gz') as tar:
                members = tar.getmembers()
                for member in members:
                    name = member.name
                    parts = name.split('/')
                    if not (member.isfile() or member.isdir()) or name.startswith('/') or '..' in parts \
                            or parts[0] != TOP:
                        raise CommandError('Paquete no válido: entrada no permitida «%s»' % name)
                for member in members:
                    parts = member.name.split('/')
                    # gvSIG/docs/<idioma>/...: solo los idiomas del entorno (assets y estilos, siempre)
                    if len(parts) >= 3 and parts[1] == dc.DOCS_DIRNAME and self._skip_lang(parts[2]):
                        continue
                    target = os.path.join(staged, *parts)
                    if member.isdir():
                        os.makedirs(target, exist_ok=True)
                        continue
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with tar.extractfile(member) as src, open(target, 'wb') as out:
                        shutil.copyfileobj(src, out)
                    os.chmod(target, 0o644)
        except (tarfile.TarError, OSError) as e:
            raise CommandError('No se ha podido leer el paquete: %s' % e)
        root = os.path.join(staged, TOP)
        if not os.path.isfile(os.path.join(root, dc.CENTRAL_MANIFEST_NAME)):
            raise CommandError('El paquete no contiene %s/%s' % (TOP, dc.CENTRAL_MANIFEST_NAME))
        for folder, dirs, _files in os.walk(root):
            for d in dirs:
                os.chmod(os.path.join(folder, d), 0o755)
        os.chmod(root, 0o755)
        return root

    def _skip_lang(self, folder):
        """¿Es la carpeta de un idioma que este entorno no usa? Las que no son de idioma se instalan."""
        if folder in ('assets', 'stylesheets') or not re.match(r'^[a-z]{2,3}(-[a-z0-9]+)*$', folder):
            return False
        return folder not in self.keep_langs

    def _swap(self, staged, dest):
        """Sustituye la carpeta de destino por la nueva con dos renombrados (la carpeta falta solo un instante)."""
        old = None
        if os.path.exists(dest):
            old = dest + '.anterior'
            shutil.rmtree(old, ignore_errors=True)
            os.rename(dest, old)
        os.rename(staged, dest)
        if old:
            shutil.rmtree(old, ignore_errors=True)
