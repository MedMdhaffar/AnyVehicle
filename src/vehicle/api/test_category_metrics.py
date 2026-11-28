"""Normal evaluation HTTP routes against isolated review evidence; no GPU/DB1."""
import csv
import io
import os
from pathlib import Path
import tempfile
from unittest.mock import patch
from django.test import SimpleTestCase
from common.evaluation import EvaluationStore


class CategoryMetricsAPITests(SimpleTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        environment = patch.dict(os.environ, {'T1_EVALUATION_ROOT': self.temp.name,
            'T1_CONSOLE_RUN_ROOT': self.temp.name})
        environment.start()
        self.addCleanup(environment.stop)
        directory = Path(self.temp.name)/'category-run'
        directory.mkdir()
        self.store = EvaluationStore(directory,run_id='category-run')
        for identity, predicted, model in [('one','nt','model-a'),('two','tunis','model-b')]:
            self.store.record(dict(id=identity,run_id='category-run',domain='plate_category',
                kind='prediction',predicted_label=predicted,model_version=model,image=None))
        self.store.review('one','FALSE','tunis',revision=0)
        self.store.review('two','TRUE',revision=0)
        self.base = '/api/t1/evaluation/runs/category-run/'

    def test_detail_prediction_csv_and_category_export_use_same_filtered_rows(self):
        detail = self.client.get(self.base,{'model':'model-a'})
        self.assertEqual(detail.status_code,200)
        scores = detail.json()['metrics']['plate_category']
        self.assertEqual(scores['evaluated'],1)
        self.assertEqual(scores['classes']['nt']['fp'],1)
        self.assertEqual(scores['classes']['tunis']['fn'],1)
        response = self.client.get(self.base+'plate-category.csv',{'model':'model-a'})
        self.assertEqual(response.status_code,200)
        self.assertEqual(response['Cache-Control'],'no-store')
        self.assertIn('waycon-plate-category-metrics-category-run.csv',response['Content-Disposition'])
        rows = list(csv.DictReader(io.StringIO(response.content.decode('utf-8-sig'))))
        self.assertEqual(len(rows),4)
        self.assertEqual(rows[2]['actual_category'],'tunis')
        self.assertEqual(rows[2]['predicted_nt'],'1')
        self.assertEqual(rows[2]['predicted_tunis'],'0')
        self.assertEqual(rows[2]['model_filter'],'model-a')
        response = self.client.get(self.base+'download.csv',{'model':'model-a'})
        rows = list(csv.DictReader(io.StringIO(response.content.decode('utf-8-sig'))))
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['ground_truth_label'],'tunis')
        self.assertEqual(rows[0]['category_f1'],'0.0')
        self.assertEqual(self.client.get(self.base).json()['metrics']['plate_category']['evaluated'],2)

    def test_invalid_correction_rejected_then_valid_correction_updates_metrics(self):
        url = self.base+'records/two/review/'
        response = self.client.post(url,dict(verdict='FALSE',revision=1),content_type='application/json')
        self.assertEqual(response.status_code,400)
        response = self.client.post(url,dict(verdict='FALSE',correct_label='idara',revision=1),content_type='application/json')
        self.assertEqual(response.status_code,200)
        scores = self.client.get(self.base).json()['metrics']['plate_category']
        self.assertEqual(scores['classes']['idara']['support'],1)
        self.assertEqual(scores['classes']['tunis']['support'],1)
        response = self.client.post(url,dict(verdict='TRUE',revision=1),content_type='application/json')
        self.assertEqual(response.status_code,409)

    def test_missing_run_and_empty_model_selection(self):
        self.assertEqual(self.client.get('/api/t1/evaluation/runs/missing/plate-category.csv').status_code,404)
        response = self.client.get(self.base+'plate-category.csv',{'model':'missing'})
        rows = list(csv.DictReader(io.StringIO(response.content.decode('utf-8-sig'))))
        self.assertEqual(len(rows),4)
        self.assertTrue(all(r['evaluated']=='0' for r in rows))
