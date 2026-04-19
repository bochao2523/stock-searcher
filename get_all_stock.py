import akshare as ak
import pandas as pd

def generate_stock_csv():
    print("正在从服务器获取最新的A股股票列表，请稍候...")
    
    # 1. 获取A股所有股票的基本信息（包含代码和名称）
    # akshare 会实时去抓取最新的列表
    stock_df = ak.stock_info_a_code_name()
    
    # 2. 筛选代码：只保留以 '60' (沪市主板) 或 '00' (深市主板) 开头的股票
    # 注意：在 akshare 中，股票代码那一列的名称通常是 'code' 或 'symbol'
    # 这里我们按 'code' 列进行筛选
    filtered_df = stock_df[stock_df['code'].str.startswith(('60', '00'))]
    
    # 3. 将结果保存为 CSV 文件
    # 使用 'utf-8-sig' 编码是为了保证你用 Excel 打开时中文不会乱码
    filename = "A股_主板股票列表.csv"
    filtered_df.to_csv(filename, index=False, encoding='utf-8-sig')
    
    print(f"✅ 搞定！共筛选出 {len(filtered_df)} 只股票。")
    print(f"文件已成功保存为当前目录下的: {filename}")

if __name__ == "__main__":
    generate_stock_csv()