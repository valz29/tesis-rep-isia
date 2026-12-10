import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:http/http.dart' as http;

import '../../../core/app_failure.dart';
import '../domain/evaluation_image.dart';
import '../domain/evaluation_image_metadata.dart';

/// FastAPI authorizes R2 access. R2 and server credentials never enter this client.
class ImageApiClient {
  final Uri baseUrl;
  final String? Function() accessToken;
  final http.Client? transport;
  ImageApiClient(this.baseUrl, this.accessToken, {this.transport});
  Map<String, String> _headers() {
    final token = accessToken();
    if (token == null || token.isEmpty) {
      throw const AppFailure(
        'Inicia sesión para guardar o consultar las imágenes',
      );
    }
    return {'Authorization': 'Bearer $token'};
  }

  Uri _path(String id) {
    if (!RegExp(r'^[a-f0-9-]{36}$').hasMatch(id)) {
      throw const AppFailure('Identificador de evaluación no válido');
    }
    return baseUrl.resolve('/v1/evaluations/$id/images');
  }

  Future<void> upload(String id, List<EvaluationImage> images) async {
    final client = transport ?? http.Client();
    try {
      final request = http.MultipartRequest('PUT', _path(id));
      request.headers.addAll(_headers());
      for (var i = 0; i < images.length; i++) {
        request.files.add(
          http.MultipartFile.fromBytes(
            'files',
            images[i].bytes,
            filename: 'image-${i + 1}.bin',
          ),
        );
      }
      final response = await client
          .send(request)
          .timeout(const Duration(minutes: 3));
      await response.stream.drain<void>().timeout(const Duration(seconds: 30));
      if (response.statusCode != 204) _fail(response.statusCode);
    } on AppFailure {
      rethrow;
    } catch (_) {
      throw const AppFailure(
        'El borrador quedó guardado, pero las fotos no se pudieron subir. Reintenta Guardar',
      );
    } finally {
      if (transport == null) client.close();
    }
  }

  /// Asks the server to analyze the stored images. Best effort: when it fails
  /// or is not configured, the saved evaluation simply stays pending.
  Future<void> analyze(String id) async {
    final client = transport ?? http.Client();
    try {
      await client
          .post(
            _path(id).replace(path: '/v1/evaluations/$id/analysis'),
            headers: _headers(),
          )
          .timeout(const Duration(seconds: 90));
    } catch (_) {
      // The record read afterwards shows the real status.
    } finally {
      if (transport == null) client.close();
    }
  }

  Never _fail(int status) => throw AppFailure(switch (status) {
    401 ||
    403 => 'Tu cuenta no tiene acceso a estas imágenes. Comprueba tu sesión',
    404 => 'La evaluación ya no está disponible',
    409 => 'El borrador cambió. Actualiza el historial antes de reintentar',
    413 => 'Una imagen supera el tamaño permitido por el servidor',
    422 => 'Se requieren tres imágenes válidas JPEG o PNG',
    _ => 'El servicio de imágenes no está disponible. Reintenta más tarde',
  });

  Future<void>? _preparing;
  DateTime? _lastPrepared;

  /// A user opening capture can wake the service while choosing their photos.
  Future<void> prepare() {
    if (_preparing != null) return _preparing!;
    if (_lastPrepared != null &&
        DateTime.now().difference(_lastPrepared!) <
            const Duration(minutes: 5)) {
      return Future.value();
    }
    _preparing = _probe();
    return _preparing!.whenComplete(() => _preparing = null);
  }

  Future<void> _probe() async {
    final client = transport ?? http.Client();
    try {
      final response = await client
          .get(baseUrl.resolve('/health'))
          .timeout(const Duration(minutes: 3));
      if (response.statusCode == 200) _lastPrepared = DateTime.now();
    } catch (_) {
      // Warming is optional; upload reports actionable failures when requested.
    } finally {
      if (transport == null) client.close();
    }
  }

  Future<List<EvaluationImage>> download(
    String id,
    List<EvaluationImageMetadata> metadata, {
    void Function(int index, EvaluationImage image)? onImage,
  }) => _download(id, metadata, onImage: onImage);

  Future<EvaluationImage> downloadFirst(
    String id,
    List<EvaluationImageMetadata> metadata,
  ) async => (await _download(id, metadata, firstOnly: true)).first;

  Future<List<EvaluationImage>> _download(
    String id,
    List<EvaluationImageMetadata> metadata, {
    bool firstOnly = false,
    void Function(int index, EvaluationImage image)? onImage,
  }) async {
    final client = transport ?? http.Client();
    try {
      final response = await client
          .get(_path(id), headers: _headers())
          .timeout(const Duration(minutes: 3));
      if (response.statusCode != 200) _fail(response.statusCode);
      final rows =
          (jsonDecode(response.body) as Map<String, dynamic>)['images'] as List;
      final expected = metadata.where((image) => image.uploaded).toList()
        ..sort((first, second) => first.position.compareTo(second.position));
      rows.sort(
        (first, second) =>
            (first['position'] as num).compareTo(second['position'] as num),
      );
      if (expected.length != 3 || rows.length != 3) {
        throw const AppFailure(
          'Todavía no están confirmadas las tres imágenes',
        );
      }
      // Fetch full-size detail images together so short-lived links do not wait
      // for previous large downloads. History asks only for the first image.
      return await Future.wait([
        for (var index = 0; index < (firstOnly ? 1 : 3); index++)
          _readImage(
            client,
            rows[index] as Map<String, dynamic>,
            expected[index],
          ).then((image) {
            onImage?.call(index, image);
            return image;
          }),
      ]);
    } on AppFailure {
      rethrow;
    } catch (_) {
      throw const AppFailure(
        'No se pudieron recuperar las imágenes. Revisa tu conexión',
      );
    } finally {
      if (transport == null) client.close();
    }
  }

  /// Small private derivative; older servers fall back to the original path.
  Future<EvaluationImage> downloadThumbnail(
    String id,
    List<EvaluationImageMetadata> metadata,
  ) async {
    final client = transport ?? http.Client();
    try {
      final uri = _path(id).replace(path: '/v1/evaluations/$id/thumbnail');
      final response = await client
          .get(uri, headers: _headers())
          .timeout(const Duration(minutes: 3));
      if (response.statusCode == 404) return await downloadFirst(id, metadata);
      if (response.statusCode != 200) _fail(response.statusCode);
      if (response.bodyBytes.isEmpty ||
          response.bodyBytes.length > 128 * 1024 ||
          !((response.headers['content-type'] ?? '').startsWith(
            'image/jpeg',
          ))) {
        throw const AppFailure('La miniatura recibida no es válida');
      }
      return EvaluationImage(response.bodyBytes);
    } on AppFailure {
      rethrow;
    } catch (_) {
      throw const AppFailure('No se pudo cargar la miniatura. Reintenta');
    } finally {
      if (transport == null) client.close();
    }
  }

  Future<EvaluationImage> _readImage(
    http.Client client,
    Map<String, dynamic> row,
    EvaluationImageMetadata expected,
  ) async {
    final uri = Uri.parse(row['url'] as String);
    if (row['position'] != expected.position ||
        uri.scheme != 'https' ||
        !uri.host.endsWith('.r2.cloudflarestorage.com') ||
        uri.userInfo.isNotEmpty ||
        uri.fragment.isNotEmpty) {
      throw const AppFailure('La referencia de imagen no es válida');
    }
    // Never forward the Supabase bearer token to the R2 signed URL.
    final file = await client
        .send(http.Request('GET', uri))
        .timeout(const Duration(seconds: 30));
    if (file.statusCode != 200) {
      await file.stream.drain<void>().timeout(const Duration(seconds: 30));
      throw const AppFailure(
        'El enlace de la imagen venció o la descarga falló. Reintenta',
      );
    }
    final bytes = <int>[];
    await for (final chunk in file.stream.timeout(
      const Duration(seconds: 30),
    )) {
      bytes.addAll(chunk);
      if (bytes.length > expected.byteSize) {
        throw const AppFailure(
          'El archivo recibido supera el tamaño registrado',
        );
      }
    }
    if (bytes.length != expected.byteSize ||
        sha256.convert(bytes).toString() != expected.sha256) {
      throw const AppFailure('La imagen recibida no coincide con el registro');
    }
    return EvaluationImage(Uint8List.fromList(bytes));
  }
}
