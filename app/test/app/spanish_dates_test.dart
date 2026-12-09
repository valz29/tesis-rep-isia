import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:rd_app/app/app.dart';
import 'package:rd_app/features/patients/presentation/patient_form_screen.dart';

import '../support/fixtures.dart';

void main() {
  testWidgets('Patient calendar stays in Spanish on an English device', (
    tester,
  ) async {
    tester.platformDispatcher.localeTestValue = const Locale('en', 'US');
    addTearDown(tester.platformDispatcher.clearLocaleTestValue);
    final dependencies = await createDependencies(seedPatient: true);
    addTearDown(dependencies.dispose);
    await tester.pumpWidget(RetinazoApp(dependencies: dependencies));
    await tester.pumpAndSettle();
    final context = tester.element(find.byType(Scaffold).first);
    Navigator.of(context).push<void>(
      MaterialPageRoute(
        builder: (_) =>
            PatientFormScreen(sesion: dependencies.session, existing: patient),
      ),
    );
    await tester.pumpAndSettle();
    final field = find.widgetWithText(TextFormField, 'Fecha de nacimiento');
    await tester.ensureVisible(field);
    await tester.tap(field);
    await tester.pumpAndSettle();
    final calendar = find.byType(DatePickerDialog);
    expect(calendar, findsOneWidget);
    final calendarContext = tester.element(calendar);
    expect(Localizations.localeOf(calendarContext), const Locale('es', 'PE'));
    final labels = MaterialLocalizations.of(calendarContext);
    expect(labels.formatMonthYear(DateTime(1980, 1, 1)), 'enero de 1980');
    expect(labels.cancelButtonLabel, 'Cancelar');
    expect(find.text(labels.cancelButtonLabel), findsOneWidget);
    expect(find.textContaining('January'), findsNothing);
    await tester.tap(find.text(labels.okButtonLabel));
    await tester.pumpAndSettle();
    expect(find.byType(DatePickerDialog), findsNothing);
    expect(find.text('01/01/1980'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });
}
