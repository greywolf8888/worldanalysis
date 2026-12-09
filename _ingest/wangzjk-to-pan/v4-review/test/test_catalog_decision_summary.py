import unittest

from catalog_decisions import summary


def described(lines):
    return summary({'id': 'source', 'title': '内容教学', 'paragraphs': lines,
                    'coverage': 'complete'}, {}).summary


class SourceSummaryTests(unittest.TestCase):
    def test_days_and_author_bio_do_not_replace_the_substantive_method(self):
        result = described(['Day1：定位与选题流程', '主讲介绍：', '文案系统创始人',
                            '课程目录', '第一天.mp4', '第二天.mp4', '文案模板.pdf'])
        self.assertEqual(result['methods'], ['Day1：定位与选题流程'])
        self.assertEqual(result['materials'], ['文案模板.pdf'])

    def test_sales_scripts_and_failure_cases_do_not_imply_supplied_files(self):
        result = described(['直播脚本优化', '失败案例拆解', '讲解智能体搭建及提示词模板',
                            '课程目录', '[1]–开营仪式.mp4', '[2]–第1课用AI做选题、剪辑.mp4'])
        self.assertEqual(result['methods'], ['[2]–第1课用AI做选题、剪辑'])
        self.assertEqual(result['materials'], ['讲解智能体搭建及提示词模板'])

    def test_claim_and_credentials_are_not_fallback_methods(self):
        result = described(['用AI搭建内容分发流程，流量获客翻10倍', '主讲介绍：',
                            '文案专家、成交文案系统创始人', '课程目录', '第一天.mp4'])
        self.assertEqual(result['methods'], ['用AI搭建内容分发流程'])


if __name__ == '__main__':
    unittest.main()
