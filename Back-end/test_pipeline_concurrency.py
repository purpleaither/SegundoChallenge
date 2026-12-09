import sys
import threading
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import multiagent_service as service


class PipelineConcurrencyTests(unittest.TestCase):
    def test_two_requests_enter_the_graph_and_keep_separate_results(self):
        barrier = threading.Barrier(2)
        graph = types.ModuleType('sistema_multiagente.graph')

        def run(question):
            barrier.wait(timeout=3)
            return {'question': question}

        graph.executar_fluxo = run
        with patch.object(service, 'configured', return_value=True):
            with patch.dict(sys.modules, {'sistema_multiagente.graph': graph}):
                with ThreadPoolExecutor(2) as executor:
                    results = list(executor.map(service.execute_pipeline, ['A', 'B']))
        self.assertEqual(results, [{'question': 'A'}, {'question': 'B'}])


if __name__ == '__main__':
    unittest.main()
